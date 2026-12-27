package main

import (
	"bytes"
	"cmp"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strings"
	"sync"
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
	case "write_file", "edit_file":
		ev.Tool, ev.Input.File = "Write", in.Call.Args.Path
	}
	return ev, true
}

// toAgy is the answer in agy's form. A command that may run is left to agy's own permissions.
func (ev event) toAgy(r reply) map[string]any {
	said := map[string]any{}
	switch {
	case r.Decision == "deny":
		said["decision"], said["reason"] = "deny", r.Reason
	case r.Input != nil:
		said["overwrite"] = map[string]string{"CommandLine": r.Input.Command}
	case r.Context != "": // it hears of nothing but the result of the command
		var result string
		if json.Unmarshal(ev.Response, &result) != nil {
			result = string(ev.Response)
		}
		said["overwriteResult"] = strings.TrimLeft(strings.TrimRight(result, "\r\n")+"\n\n"+r.Context, "\n")
	}
	return said
}

// patched names the files that a patch of Codex has under one of these headings.
func (ev event) patched(headings ...string) (paths []string) {
	for _, line := range strings.Split(ev.Input.Command, "\n") {
		for _, heading := range headings {
			if path, ok := strings.CutPrefix(line, "*** "+heading+": "); ok {
				if path = strings.TrimSpace(path); !filepath.IsAbs(path) {
					path = filepath.Join(ev.Cwd, path)
				}
				paths = append(paths, path)
			}
		}
	}
	return paths
}

// deletes is the rm that stands for what a patch deletes, "" when it deletes nothing.
func (ev event) deletes() string {
	if ev.Tool != patchTool {
		return ""
	}
	command := ""
	for _, path := range ev.patched("Delete File") {
		command += " " + quoted(path)
	}
	if command == "" {
		return ""
	}
	return "rm --" + command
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
	file, line := filepath.Join(filepath.Dir(bin), "path.sh"), pathLine(filepath.Dir(bin))
	if text, err := os.ReadFile(file); err != nil || string(text) != line {
		staged := fmt.Sprintf("%s.%d", file, os.Getpid())
		if os.WriteFile(staged, []byte(line), 0o600) != nil || os.Rename(staged, file) != nil {
			return ""
		}
	}
	return ". " + quoted(file) + " || exit\n" + command
}

var runsFiles = regexp.MustCompile(`\.sh\b|\b(?:ba|z|da|k)?sh\b|\bsource\b|\bmake\b`)

// callsTools reports a program that runs a file in which one with a stand-in is named, or a
// file that runs another one. Only in Claude Code and omp do the shells find the stand-ins
// by themselves; elsewhere the command has to bring them.
func (run running) callsTools() bool {
	if run.away || run.boxed {
		return false
	}
	at := func(path string) string {
		if filepath.IsAbs(path) || run.cwd == "" {
			return path
		}
		return filepath.Join(run.cwd, path)
	}
	script := func(path string) bool {
		_, err := os.Stat(at(path))
		return err != nil || namesTool(scriptText(at(path))) // the command can be about to write it
	}
	var words []string // without the options
	code := "cmepr"    // the options after which code comes in place of a file
	if shells[run.name] {
		code = "c"
	}
	typed := false
	for _, arg := range run.args {
		if arg.known && !strings.HasPrefix(arg.text, "-") {
			words = append(words, arg.text)
		} else if len(words) == 0 && !strings.HasPrefix(arg.text, "--") {
			typed = typed || strings.ContainsAny(arg.text, code)
		}
	}
	switch {
	case run.file != "" && !shells[run.name] && !interpreter.MatchString(run.name):
		return script(run.file)
	case runners[run.name] && namesTool(packageScript(at("package.json"), words)):
		return true
	case run.name == "make" || run.name == "just":
		return slices.ContainsFunc([]string{"GNUmakefile", "makefile", "Makefile", "justfile", "Justfile", ".justfile"}, func(name string) bool {
			return namesTool(scriptText(at(name)))
		})
	case shells[run.name] || interpreter.MatchString(run.name) || run.name == "." || run.name == "source":
		return len(words) > 0 && !typed && script(words[0])
	}
	return false
}

// scriptText is "" for what is no script: a program, a folder, a file of a megabyte.
func scriptText(path string) string {
	info, err := os.Stat(path)
	if err != nil || !info.Mode().IsRegular() || info.Size() > 1<<20 {
		return ""
	}
	text, err := os.ReadFile(path)
	if err != nil || bytes.IndexByte(text[:min(len(text), 8<<10)], 0) >= 0 {
		return ""
	}
	return string(text)
}

// packageScript is the text of the script that a package manager is asked for, and of the
// ones that it names.
func packageScript(path string, words []string) (text string) {
	var pack struct {
		Scripts map[string]string `json:"scripts"`
	}
	if json.Unmarshal([]byte(scriptText(path)), &pack) != nil {
		return ""
	}
	asked := strings.Join(words[:min(len(words), 2)], " ") // run build, or test
	for range pack.Scripts {
		for name, script := range pack.Scripts {
			plain := strings.TrimPrefix(strings.TrimPrefix(name, "pre"), "post")
			if slices.Contains(strings.Fields(asked), name) || slices.Contains(strings.Fields(asked), plain) {
				text, asked = text+"\n"+script, asked+" "+script
				delete(pack.Scripts, name)
			}
		}
	}
	return text
}

var toolNames = sync.OnceValue(func() *regexp.Regexp {
	names := append(slices.Collect(maps.Keys(cloudTools)), "git", "rm")
	return regexp.MustCompile(`\b(?:` + strings.Join(names, "|") + `)\b`)
})

func namesTool(text string) bool {
	return text != "" && (toolNames().MatchString(text) || runsFiles.MatchString(text))
}

// silent is the answer of a hook with nothing to say. agy wants JSON all the same.
func (ev event) silent(out io.Writer) error {
	if ev.Host != agy {
		return nil
	}
	_, err := io.WriteString(out, "{}\n")
	return err
}
