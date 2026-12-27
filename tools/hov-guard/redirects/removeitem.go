package main

import (
	"bytes"
	"cmp"
	_ "embed"
	"encoding/json"
	"fmt"
	"regexp"
	"strings"
	"time"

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

const winOwn = `split-path\s+(?:-(?:path|parent)\s+)*\$(?:script:)?myinvocation\.mycommand\.(?:path|definition)(?:\s+-parent)?`

var (
	// What can get to Remove-Item: its names, a script, a module, and text that is run.
	winReaches = regexp.MustCompile(`(?im)\b(?:remove-item|ri|rm|rmdir|rd|del|erase|import-module|ipmo|invoke-expression|iex)\b|\.psm?1\b|^\s*[.&]|[;|{(]\s*[.&]\s`)
	winMeans   = regexp.MustCompile(`(?is)^\s*\$env:` + keep.Named + `\s*=\s*(.*)$`)
	// What can keep the PATH of this one shell for every later one, as installers do. In the
	// registry that is a key of the name Environment.
	winSaves = regexp.MustCompile(`(?i)\bSetEnvironmentVariable\b|\bsetx\b|\b(?:HKCU|HKEY_CURRENT_USER|HKLM|HKEY_LOCAL_MACHINE)\b[^\n]*[:\\/]Environment\b|SubKey\(\s*["']Environment\b`)
	// What a statement runs or takes in. An & in front of it ends the statement before.
	winRuns    = regexp.MustCompile(`(?i)^\s*(?:(\$[\w:]+)\s*\+?=\s*)?(\.\s+|return\s+|(?:import-module|ipmo|using\s+module)\s+(?:-(?:name|force)\s+)*)?("[^"]+"|'[^']+'|[^\s;|&"']+)`)
	winLooks   = regexp.MustCompile(`(?i)^\s*(?:test-path|resolve-path|split-path|select-string|unblock-file|get-\w+|write-\w+|echo|gci|gc|gi|ls|dir|cat|type|git\s+(?:add|blame|diff|log|show|status))\b[^>]*$`)
	winText    = regexp.MustCompile(`(?im)(?:^|[;|&({=])\s*(?:invoke-expression|iex)\b`)
	winScripts = regexp.MustCompile(`(?i)\$(?:\{psscriptroot\}|psscriptroot\b)`)
	// The folder of a script as it was asked for before that, inside a text or as a value.
	winBefore = regexp.MustCompile(`(?i)\$\(\s*` + winOwn + `\s*\)|` + winOwn)
	// The same in a Bash script, and the folder that a cd in brackets prints.
	ownFolder   = regexp.MustCompile("\\$\\(\\s*dirname\\s+(?:--\\s+)?\"?\\$(?:0|\\{0\\}|BASH_SOURCE\\b|\\{BASH_SOURCE(?:\\[0\\])?(?::-\\$0)?\\})\"?\\s*\\)|\\$\\{(?:0|BASH_SOURCE(?:\\[0\\])?)%/\\*\\}")
	otherFolder = regexp.MustCompile("([\"=])\\$\\(\\s*(?:CDPATH=\\s*)?cd\\s+(?:-P\\s+)?(?:--\\s+)?\"?([^\"()`&;|<>]+?)\"?\\s*(?:>\\s*/dev/null(?:\\s+2>&1)?\\s*)?&&\\s*pwd(?:\\s+-P)?\\s*\\)")
	// What PowerShell only takes as the first thing in a text.
	winFirst = regexp.MustCompile(`(?i)^\s*(?:using\s|param\s*\(|\[\s*cmdletbinding|(?:dynamicparam|begin|process|end|clean)\s*\{)`)
)

func (ev event) inWindowsShell() bool { return host.Windows && ev.Tool == powerShell }

// unasked is a command of the PowerShell tool in a session where Claude Code asks about nothing.
func (ev event) unasked() bool { return ev.inWindowsShell() && ev.Mode == "bypassPermissions" }

// withStandIns is the input of the tool with that function and the folder of links in front of the
// command, nil when it does not need them. calls says that it runs a script that names a tool, and
// saves that one of its scripts could keep PATH for good, which then has to stay as it is.
//
// Outside bypassPermissions a rule that lets one exact command run without a question does not
// cover that command with our line in front, so there only one that hides a delete gets it.
func (ev event) withStandIns(calls, saves bool) map[string]any {
	if !ev.inWindowsShell() || winFirst.MatchString(winPlain(ev.Input.Command)) {
		return nil
	}
	if ev.unasked() && !calls && !winReaches.MatchString(ev.Input.Command) {
		return nil
	}
	hides, keeps := ev.hides()
	if !ev.unasked() && !hides {
		return nil
	}
	saves = saves || keeps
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

// hides looks for a delete that only shows when the command runs, in the command and in the scripts
// it starts: of a folder that the text does not tell, or in a script one that is refused when it is
// typed. saves is the one of withStandIns.
func (ev event) hides() (found, saves bool) {
	type part struct {
		heard
		ps bool // for PowerShell, and not for Bash
	}
	const parts = 50
	todo, seen := []part{{heard{filepath.Clean(ev.Cwd), ev.Input.Command, ""}, true}}, map[string]bool{}
	until := time.Now().Add(patience)
	for n := 0; n < len(todo); n++ {
		one := todo[n]
		if n >= parts || time.Now().After(until) {
			return true, true
		}
		if key := fmt.Sprint(one.ps, one.cwd, "\n", one.text); seen[key] {
			continue
		} else {
			seen[key] = true // scripts can start each other
		}
		saves = saves || winSaves.MatchString(one.text)
		read := func(command string) (*decider, answer) {
			d := newDecider()
			d.plugin, d.native, d.timeout, d.hears = true, one.ps, time.After(time.Until(until)), make(chan heard, parts)
			a := d.decide(request{Command: command, Cwd: one.cwd, NoStandIn: true})
			saves = saves || d.saves.Load()
			for more := true; more; {
				select {
				case script := <-d.hears:
					if ext := strings.ToLower(filepath.Ext(script.file)); ext != ".ps1" && ext != ".psm1" { // see winStarted
						todo = append(todo, part{script, false})
					}
				default:
					more = false
				}
			}
			return d, a
		}
		command := one.text
		if one.ps {
			d, a := read("powershell -Command " + quoted(command))
			if a.Rule == ruleSlow {
				return true, true
			}
			found = found || d.unsure.Load() || n > 0 && a.Decision == "deny" || winText.MatchString(winSpoken.ReplaceAllString(winPlain(command), ""))
			for _, script := range winStarted(one.cwd, command) {
				path := script.file
				if key := script.cwd + "\n" + path; seen[key] {
					continue
				} else {
					seen[key] = true
				}
				if len(todo) > parts || time.Now().After(until) {
					return true, true
				}
				text, err := os.ReadFile(path)
				// It is in a folder nobody can tell, not in UTF-8, or written on the way.
				found = found || err != nil || bytes.IndexByte(text, 0) >= 0 || n == 0 && winWrites(command, filepath.Base(path))
				folder := os.Native(filepath.Dir(path))
				script.text = winBefore.ReplaceAllStringFunc(strings.TrimPrefix(string(text), "\ufeff"), func(own string) string {
					if own[0] == '$' {
						return folder
					}
					return winLiteral(folder)
				})
				script.text = winScripts.ReplaceAllLiteralString(script.text, folder)
				todo = append(todo, part{script, true})
			}
			command = forEveryShell(command)
		} else {
			if one.file != "" && ownFolder.MatchString(command) {
				command = "hov_guard_own=" + quoted(filepath.Dir(one.file)) + "\n" + ownFolder.ReplaceAllLiteralString(command, "${hov_guard_own}")
			}
			command = otherFolder.ReplaceAllStringFunc(command, func(cd string) string {
				if m := otherFolder.FindStringSubmatch(cd); m[1] == "=" {
					return `="` + m[2] + `"`
				} else {
					return m[1] + m[2]
				}
			})
		}
		d, a := read(command)
		if a.Rule == ruleSlow {
			return true, true
		}
		found = found || d.calls.Load() || n == 0 && d.missing.Load() || n > 0 && a.Decision == "deny" && a.known() || !one.ps && d.unsure.Load()
	}
	return found, saves
}

// runs is what a part of the statement runs or takes in, "" for a text in quotes that no & or
// dot stands in front of.
func (s winStatement) runs(part string) string {
	m := winRuns.FindStringSubmatch(part)
	if m == nil || strings.ContainsAny(m[3][:1], `"'`) && m[2] == "" && !(s.called && strings.HasPrefix(strings.TrimSpace(s.text), m[3])) {
		return ""
	}
	return strings.Trim(m[3], `"'`)
}

// winWrites reports a command that names its script in a place where it can be written.
func winWrites(text, name string) bool {
	for _, s := range winStatements("", winPlain(text)) {
		for _, one := range winParts(s.text) {
			has := func(text string) bool { return strings.Contains(strings.ToLower(text), strings.ToLower(name)) }
			if has(one) && !has(s.runs(one)) && !winLooks.MatchString(one) {
				return true
			}
		}
	}
	return false
}

// winStarted gives the PowerShell scripts that a text runs by name, each with the folder it runs in.
func winStarted(cwd, text string) (scripts []heard) {
	for _, s := range winStatements(cwd, winPlain(text)) {
		for _, one := range winParts(s.text) {
			name := s.runs(one)
			at := into(s.cwd, name)
			switch ext := strings.ToLower(filepath.Ext(name)); {
			case ext == ".ps1" || ext == ".psm1":
				scripts = append(scripts, heard{s.cwd, "", at})
			case strings.ContainsAny(name, `\/`) && isRegular(at+".ps1"):
				scripts = append(scripts, heard{s.cwd, "", at + ".ps1"})
			}
		}
	}
	return scripts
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
	return "Invoke-Expression ([System.IO.File]::ReadAllText(" + winLiteral(os.Native(file)) + ")) # hov-guard looks at each folder this deletes\n"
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
