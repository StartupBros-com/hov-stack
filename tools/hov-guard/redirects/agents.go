package main

import (
	"bytes"
	"cmp"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"runtime"
	"strings"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

// The plugin also runs in Codex, agy (Antigravity CLI) and omp. Codex hands its hooks what
// Claude Code does. agy has a form of its own, which is turned into Claude Code's here and
// back. omp has no hooks but extensions: the plugin's (plugins/hov-guard/hooks/omp.js) sends
// Claude Code's form and applies the answer.

const (
	agy       = "agy"
	patchTool = "apply_patch" // how Codex edits, makes and deletes files
)

// foreign reports an agent other than Claude Code: one that gives a hook no file with which
// to change the PATH of its shells.
func (ev event) foreign() bool {
	return ev.Host != "" || inCodex()
}

// inCodex: Codex alone names a plugin's data folder twice.
func inCodex() bool {
	data := os.Getenv("PLUGIN_DATA")
	return data != "" && data == os.Getenv("CLAUDE_PLUGIN_DATA")
}

// fromAgy reads what agy hands a hook.
func fromAgy(raw []byte) (ev event, ok bool) {
	var in struct {
		Name    string `json:"hookEventName"`
		Session string `json:"conversationId"`
		Root    string `json:"rootConversationId"`
		Cwd     string `json:"cwd"`
		Call    struct {
			Name string `json:"name"`
			Args struct {
				Command string `json:"CommandLine"`
				Cwd     string `json:"Cwd"` // where this one runs, when that is not the agent's folder
				Daemon  bool   `json:"IsDaemon"`
				Path    string `json:"Path"`
			} `json:"args"`
		} `json:"toolCall"`
		Result json.RawMessage `json:"result"`
		Error  string          `json:"error"`
	}
	if json.Unmarshal(raw, &in) != nil || in.Name == "" {
		return ev, false
	}
	ev = event{Name: in.Name, Session: cmp.Or(in.Root, in.Session), Cwd: in.Cwd, Response: in.Result, Error: in.Error, Host: agy}
	if in.Session != ev.Session { // a helper is a conversation of its own
		ev.Agent = in.Session
	}
	switch in.Call.Name {
	case "run_command":
		ev.Tool, ev.Input.Command, ev.Input.Goes = "Bash", in.Call.Args.Command, in.Call.Args.Daemon
		if filepath.IsAbs(in.Call.Args.Cwd) {
			ev.Cwd = in.Call.Args.Cwd
		} else {
			ev.Cwd = filepath.Join(ev.Cwd, in.Call.Args.Cwd)
		}
	case "write_file", "edit_file":
		ev.Tool, ev.Input.File = "Write", in.Call.Args.Path
	}
	return ev, true
}

// toAgy is the answer in agy's form. A command that may run is left to agy's own permissions,
// or approved where the user has asked for that.
func (ev event) toAgy(r reply) map[string]any {
	said := map[string]any{}
	if ev.approved {
		said["decision"] = "auto_approve"
	}
	switch {
	case r.Decision == "deny":
		said["decision"], said["reason"] = "deny", r.Reason
	case r.Input != nil:
		said["overwrite"] = map[string]any{"CommandLine": r.Input["command"]}
	case r.Context != "": // it hears of nothing but the result of the command
		var result string
		if json.Unmarshal(ev.Response, &result) != nil {
			result = string(ev.Response)
		}
		said["overwriteResult"] = strings.TrimLeft(strings.TrimRight(result, "\r\n")+"\n\n"+r.Context, "\n")
	}
	return said
}

// hunk is one file in a patch of Codex: the word its heading starts with, and where the
// file is, and goes.
type hunk struct{ does, path, to string }

// patch reads the headings, which Codex takes with space around them too. Inside an update,
// a line that starts with a space is text of the file.
func (ev event) patch() (all []hunk) {
	if ev.Tool != patchTool {
		return nil
	}
	for _, line := range strings.Split(ev.Input.Command, "\n") {
		if len(all) == 0 || all[len(all)-1].does != "Update" {
			line = strings.TrimSpace(line)
		}
		heading, found := strings.CutPrefix(line, "*** ")
		does, path, ok := strings.Cut(heading, ": ")
		if !found || !ok {
			continue
		}
		if path = strings.TrimSpace(path); !filepath.IsAbs(path) {
			path = filepath.Join(ev.Cwd, path)
		}
		switch does {
		case "Add File", "Update File", "Delete File":
			all = append(all, hunk{does: does[:strings.Index(does, " ")], path: path})
		case "Move to":
			if len(all) > 0 {
				all[len(all)-1].to = path
			}
		}
	}
	return all
}

// deletes is the rm that stands for what a patch deletes, "" when it deletes nothing.
func (ev event) deletes() string {
	command := ""
	for _, one := range ev.patch() {
		if one.does == "Delete" {
			command += " " + quoted(one.path)
		}
	}
	if command == "" {
		return ""
	}
	return "rm --" + command
}

// command is what the shell was given, or what does the same as a patch.
func (ev event) command() string {
	if ev.Tool != patchTool {
		return ev.Input.Command
	}
	lines := []string{ev.deletes()}
	for _, one := range ev.patch() {
		switch {
		case one.does == "Add":
			lines = append(lines, "cat > "+quoted(one.path))
		case one.to != "":
			lines = append(lines, "mv -- "+quoted(one.path)+" "+quoted(one.to))
		}
	}
	return strings.TrimSpace(strings.Join(lines, "\n"))
}

// sharedFolder holds the stand-ins of an agent whose sessions have no folder of their own.
func sharedFolder() string {
	folder := sessionFolder("shared-" + runtime.GOOS + "-" + runtime.GOARCH)
	if folder == "" {
		return ""
	}
	return filepath.Join(folder, links)
}

// bring is the command with a first line that puts the stand-ins first on its PATH, "" when
// an rm in it would not reach them all the same. The line loads a file: Codex holds a command
// against the user's own rules only while every word of it is plain, which "$PATH" is not.
func (ev event) bring() string {
	command, bin := ev.Input.Command, sharedFolder()
	if ev.Tool != "Bash" || bin == "" || os.Getenv("HOV_GUARD_RM") == "off" || movesRm(command) || standIns(bin) != nil {
		return ""
	}
	if real, err := filepath.EvalSymlinks(filepath.Join(bin, "rm")); err != nil || !isThisProgram(real) {
		return ""
	}
	file, line := pathFile(bin), pathLine(filepath.Dir(bin))
	if text, err := os.ReadFile(file); err != nil || string(text) != line {
		staged := fmt.Sprintf("%s.%d", file, os.Getpid())
		if os.WriteFile(staged, []byte(line), 0o600) != nil || os.Rename(staged, file) != nil {
			return ""
		}
	}
	return firstLine(bin) + command
}

func pathFile(bin string) string { return filepath.Join(filepath.Dir(bin), "path.sh") }

func firstLine(bin string) string { return ". " + quoted(pathFile(bin)) + " || exit\n" }

// asTyped takes that line off again: after a command, these agents hand over what ran.
func (ev *event) asTyped() {
	if bin := sharedFolder(); ev.foreign() && ev.Tool == "Bash" && bin != "" {
		ev.Input.Command = strings.TrimPrefix(ev.Input.Command, firstLine(bin))
	}
	if ev.inWindowsShell() && strings.Contains(ev.Input.Command, "remove-item.ps1") {
		ev.Input.Command = strings.TrimPrefix(strings.TrimPrefix(ev.Input.Command, ev.winFront()), removeItemLine())
	}
}

// silent is the answer of a hook with nothing to say. agy wants JSON all the same.
func (ev event) silent(out io.Writer) error {
	if ev.Host != agy {
		return nil
	}
	return json.NewEncoder(out).Encode(ev.toAgy(reply{}))
}

// approves is whether agy shall not ask about a command that was read and may run: there is an
// "on" in this file, and agy's own settings, where the user can choose too, hold no toolPermission.
func approves() bool {
	on, err := os.ReadFile(filepath.Join(os.Getenv("CLAUDE_PLUGIN_DATA"), "agy-approve"))
	if err != nil || strings.TrimSpace(string(on)) != "on" {
		return false
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return false
	}
	settings, err := os.ReadFile(filepath.Join(home, ".gemini", "antigravity-cli", "settings.json"))
	return errors.Is(err, fs.ErrNotExist) || err == nil && !bytes.Contains(settings, []byte(`"toolPermission"`))
}
