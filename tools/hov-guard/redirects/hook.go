package main

import (
	"bytes"
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"io"
	"io/fs"
	"maps"
	"os/exec"
	"regexp"
	"slices"
	"strings"
	"time"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/spare"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/standin"
)

// The hov-guard plugin (plugins/hov-guard) runs this program as its hook, so an install
// needs neither Node nor Go. The harness has hooks/PreToolUse/hov-guard.js for the same
// job, which also reads the harness's own switches and house rules.

// event is what Claude Code hands a hook, as far as it is used here. Codex and the extension
// for omp (plugins/hov-guard/hooks/omp.js) send the same; agy's own form is in agents.go.
type event struct {
	Name    string `json:"hook_event_name"`
	Session string `json:"session_id"`
	Agent   string `json:"agent_id"` // a helper of that session
	Tool    string `json:"tool_name"`
	Cwd     string `json:"cwd"`
	Input   struct {
		Command string `json:"command"`
		Goes    bool   `json:"run_in_background"`
		File    string `json:"file_path"`
		Book    string `json:"notebook_path"`
	} `json:"tool_input"`
	// What came of it, for a hook that runs after: the one of a command that worked, or the other.
	Response json.RawMessage `json:"tool_response"`
	Error    string          `json:"error"`
	Host     string          `json:"harness"` // "omp" or "agy"
	approved bool            // agy is told to ask nothing about this command
	Mode     string          `json:"permission_mode"`

	raw []byte // all of it
}

func (ev event) runs() bool {
	return (ev.Tool == "Bash" || ev.Tool == "Monitor" || ev.Tool == powerShell) && ev.Input.Command != "" || ev.patch() != nil
}

// wrote names the files that a tool of the agent has written, none for any other event.
func (ev event) wrote() (paths []string) {
	if ev.Name != "PostToolUse" {
		return nil
	}
	switch ev.Tool {
	case "Edit", "Write", "MultiEdit", "NotebookEdit":
		if path := cmp.Or(ev.Input.File, ev.Input.Book); filepath.IsAbs(path) {
			return []string{path}
		}
	case patchTool: // a new file is found like one that a command made, and so is the loss of an old one there
		for _, one := range ev.patch() {
			if one.does == "Update" {
				paths = append(paths, cmp.Or(one.to, one.path))
			}
		}
	}
	return paths
}

// before is what the file held when such a tool wrote it: nil when the agent does not say.
func (ev event) before() []byte {
	var said struct {
		Type string  `json:"type"`
		File *string `json:"originalFile"`
		Book *string `json:"original_file"`
	}
	json.Unmarshal(ev.Response, &said)
	if text := cmp.Or(said.File, said.Book); text != nil {
		return []byte(*text)
	}
	if said.Type == "create" {
		return []byte{}
	}
	return nil
}

func readEvent(in io.Reader) (ev event, err error) {
	raw, err := io.ReadAll(io.LimitReader(in, 16<<20))
	if err != nil {
		return ev, err
	}
	if from, ok := fromAgy(raw); ok {
		ev = from
	} else {
		err = json.Unmarshal(raw, &ev)
	}
	ev.raw = raw
	ev.asTyped()
	return ev, err
}

// reply is what a hook prints: a refusal, or something the agent is told.
type reply struct {
	Event    string         `json:"hookEventName"`
	Decision string         `json:"permissionDecision,omitempty"`
	Reason   string         `json:"permissionDecisionReason,omitempty"`
	Context  string         `json:"additionalContext,omitempty"`
	Input    map[string]any `json:"updatedInput,omitempty"` // to run in place of what was typed
}

func (ev event) answer(out io.Writer, r reply) error {
	enc := json.NewEncoder(out)
	enc.SetEscapeHTML(false)
	r.Event = cmp.Or(ev.Name, "PreToolUse")
	if ev.Host == agy {
		return enc.Encode(ev.toAgy(r))
	}
	return enc.Encode(map[string]reply{"hookSpecificOutput": r})
}

// copies keeps what Git does not hold (package spare): a copy before the command, and after
// it a word about what it destroyed. Its own faults stay here.
func (ev event) copies(out io.Writer) error {
	about := spare.Event{Session: spare.Agent(ev.Session, ev.Agent), Command: ev.command(), Cwd: ev.Cwd, Said: string(ev.Response) + ev.Error,
		Goes: ev.Input.Goes || ev.Tool == "Monitor" || bytes.Contains(ev.Response, []byte(`"backgroundTaskId":"`))}
	said := make(chan string, 1)
	go func() {
		defer close(said)
		defer func() { recover() }()
		for _, path := range ev.wrote() {
			spare.Wrote(about, path, ev.before())
		}
		switch {
		case !ev.runs():
		case ev.Name == "PostToolUse" || ev.Name == "PostToolUseFailure":
			said <- spare.After(about)
		default:
			spare.Before(about)
		}
	}()
	select {
	case text := <-said:
		if text != "" {
			return ev.answer(out, reply{Context: text})
		}
	case <-time.After(copying): // a hook that Claude Code has to stop counts as a refusal
		keep.Record(map[string]any{"via": "copies", "reason": "out of time", "event": ev.Name, "path": ev.Cwd})
	}
	return ev.silent(out)
}

// How long the copies may hold a command up. They mostly take some milliseconds; a disk that
// has stalled can hold one file for longer than package spare allows for all of them.
const copying = 5 * time.Second

// keepOnly answers any of the three events with the copies alone, for a machine where
// another hook asks about the command itself.
func keepOnly(in io.Reader, out io.Writer) error {
	ev, err := readEvent(in)
	if err != nil {
		return err
	}
	if self, err := os.Executable(); err == nil && ev.runs() {
		lateTools(filepath.Join(filepath.Dir(self), links)) // where our installer puts them
	}
	return ev.copies(out)
}

// powerShell is the tool of Claude Code that runs a command there and not in Bash.
const powerShell = "PowerShell"

// known reports a refusal over something the check has seen, and not over what it could not
// read or would leave to a stand-in.
func (a answer) known() bool {
	return !slices.Contains([]string{ruleUnread, ruleUnchecked, ruleSlow, ruleFault}, a.Rule)
}

// hook answers a PreToolUse event: nothing for a command that may run, a denial for one
// that may not. After a command it says what the command destroyed.
func hook(in io.Reader, out io.Writer) error { return hookFor(in, out, false) }

// hookFor with refuses set only ever refuses a command or says something about one. It neither
// changes nor approves one, which is what Anthropic's plugin directory asks of a hook.
func hookFor(in io.Reader, out io.Writer, refuses bool) error {
	ev, err := readEvent(in)
	if err != nil {
		return err
	}
	if folder := sessionFolder(ev.Session); ev.runs() && folder != "" && !ev.foreign() {
		lateTools(filepath.Join(folder, links))
	} else if ev.Host == "omp" {
		lateTools(sharedFolder())
	}
	if !ev.runs() || ev.Name == "PostToolUse" || ev.Name == "PostToolUseFailure" {
		return ev.copies(out)
	}
	req := request{Command: ev.Input.Command, Cwd: ev.Cwd, NoStandIn: true}
	if ev.Tool == patchTool {
		req.Command = ev.deletes()
	}
	judge := func() (*decider, answer) {
		d := newDecider()
		d.plugin, d.cells, d.brings = true, ev.Host == "omp", ev.foreign() && ev.Host != "omp" || ev.unasked()
		d.native = ev.Tool == powerShell && req.Command != ev.Input.Command
		return d, d.decide(req)
	}
	var d *decider
	var a answer
	calls, saves, unsure := false, false, false
	if ev.Tool == powerShell { // as such, and then the tools that are the same in every shell
		req.Command = "powershell -Command " + quoted(ev.Input.Command)
		if d, a = judge(); a.Decision != "deny" {
			req.Command = forEveryShell(ev.Input.Command)
			other, b := judge()
			unsure = d.unsure.Load() || other.unsure.Load()
			if calls, saves = other.calls.Load(), other.saves.Load(); b.Decision == "deny" && b.known() {
				d, a = other, b
			}
		}
	} else {
		d, a = judge()
	}
	with := "" // the command with the stand-in put in front, where the shells do not have it
	if a.Decision == "deny" && (a.Rule == ruleUnchecked || a.Rule == ruleUnread) {
		if ev.foreign() && !refuses {
			with = ev.bring()
		}
		if with != "" || !ev.foreign() && standInComing(ev.Session, req.Command) {
			req.NoStandIn = false
			d, a = judge()
		}
	}
	d.note(a, req.Cwd, "hook")
	if a.Decision == "deny" {
		if ev.Tool == powerShell {
			a = a.inPowerShell()
		}
		return ev.answer(out, reply{Decision: "deny", Reason: a.Message})
	}
	if refuses {
		if ev.inWindowsShell() && unsure { // without our line in front, nothing looks at the folder when it runs
			a = answer{Decision: "deny", Rule: ruleUnchecked, Message: refused + "\nIt deletes a folder that is not written out in the command, so nothing can say what that folder is.\nWrite the path out in full."}
			d.note(a, req.Cwd, "hook")
			return ev.answer(out, reply{Decision: "deny", Reason: a.Message})
		}
		return ev.copies(out)
	}
	ev.approved = ev.Host == agy && a.Rule == "" && !d.missing.Load() && !d.blind.Load() && approves() // it was read, all of it
	if in := ev.withStandIns(calls, saves); in != nil {
		ev.copies(io.Discard)
		r := reply{Input: in} // and no word on whether it may run
		if !ev.unasked() {
			r.Context = "hov-guard put a line in front of this command, because it can delete something that only shows when it runs. The line has hov-guard look at each folder first. " +
				"If Claude Code refuses the command, a rule for this exact command does not cover that line: tell the user, who can allow it or run it in a terminal."
		}
		return ev.answer(out, r)
	}
	if with == "" && d.calls.Load() {
		with = ev.bring()
	}
	if with == "" {
		return ev.copies(out)
	}
	ev.copies(io.Discard) // which says nothing before a command
	return ev.answer(out, reply{Decision: "allow", Input: map[string]any{"command": with}})
}

// Each session has a folder of links under the names of the programs this one stands in
// for. Its shells get that folder first on PATH, so that a script which calls rm or
// kubectl reaches the check too. The folder also holds the name of the file that puts it
// there, which is how the hook tells that a session has it.
const (
	links   = "bin"
	envNote = "env-file"
)

var plainName = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_-]*$`)

// sessionFolder is "" when there is none to be had.
func sessionFolder(session string) string {
	data := os.Getenv("CLAUDE_PLUGIN_DATA")
	if !filepath.IsAbs(data) || strings.Contains(data, ":") || !plainName.MatchString(session) {
		return ""
	}
	return filepath.Join(data, "sessions", session)
}

func pathLine(folder string) string {
	return "export PATH=" + quoted(filepath.Join(folder, links)) + `:"$PATH"` + "\n"
}

// startSession sets the folder up for the session that is starting, resuming or was just
// compacted.
func startSession(in io.Reader) error {
	ev, err := readEvent(in)
	if err != nil {
		return err
	}
	if ev.foreign() {
		return standIns(sharedFolder())
	}
	folder, envFile := sessionFolder(ev.Session), os.Getenv("CLAUDE_ENV_FILE")
	if folder == "" || envFile == "" {
		return errors.New("Claude Code named no session, or no file for its shells to load")
	}
	// The person can have set this variable to a file that the shells of all sessions load, and
	// what does not come from Claude Code finds that one.
	if !strings.HasPrefix(filepath.Base(envFile), "sessionstart-hook-") && !strings.Contains(envFile, ev.Session) {
		return errors.New(envFile + " is not a file of this session alone, and is left as it is")
	}
	if err := standIns(filepath.Join(folder, links)); err != nil {
		return err
	}
	text, err := os.ReadFile(envFile)
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	if line := pathLine(folder); !strings.Contains(string(text), line) {
		f, err := os.OpenFile(envFile, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
		if err != nil {
			return err
		}
		if len(text) > 0 && !strings.HasSuffix(string(text), "\n") {
			line = "\n" + line
		}
		if _, err := f.WriteString(line); err != nil {
			f.Close()
			return err
		}
		if err := f.Close(); err != nil {
			return err
		}
	}
	return os.WriteFile(filepath.Join(folder, envNote), []byte(envFile), 0o600)
}

// standIns fills a folder with a link for each program this one stands in for.
func standIns(bin string) error {
	self, err := os.Executable()
	if err != nil {
		return err
	}
	data := os.Getenv("CLAUDE_PLUGIN_DATA")
	if bin == "" {
		return errors.New("CLAUDE_PLUGIN_DATA names no folder for this plugin")
	}
	tidy(filepath.Join(data, "sessions"), self)
	if err := os.MkdirAll(bin, 0o700); err != nil {
		return err
	}
	defer looked(bin, time.Now())
	names := append(slices.Collect(maps.Keys(cloudTools)), "git", "rm")
	for _, name := range names {
		if !onThisHost(name) { // or `command -v` would say it is
			os.Remove(filepath.Join(bin, name+exe))
		} else if err := link(self, filepath.Join(bin, name+exe)); err != nil {
			return err
		}
	}
	return nil
}

// lateTools adds the tools that were installed since a folder of links was filled, or a script
// could call one unchecked until the next session. Installing one changes the folder it goes
// into, so most commands only cost a look at how old those are.
func lateTools(bin string) {
	filled, err := os.Stat(bin)
	if err != nil {
		return
	}
	if !slices.ContainsFunc(toolFolders(), func(dir string) bool {
		if !host.Windows && aDrive.MatchString(dir) { // slow to ask, and no tool there has a name without .exe
			return false
		}
		info, err := os.Stat(dir)
		return err == nil && info.ModTime().After(filled.ModTime()) && !os.SameFile(info, filled)
	}) {
		return
	}
	self, err := os.Executable()
	if err != nil {
		return
	}
	defer looked(bin, time.Now())
	for name := range cloudTools {
		if _, err := os.Lstat(filepath.Join(bin, name+exe)); err != nil && onThisHost(name) {
			link(self, filepath.Join(bin, name+exe))
		}
	}
}

// looked notes when a folder of links was last filled. The time of a file can be a little
// behind the clock.
func looked(bin string, at time.Time) {
	at = at.Add(-time.Second)
	os.Chtimes(bin, at, at)
}

// toolFolders are where the session's shells may find a tool. A hook can have a shorter PATH
// than they do.
func toolFolders() []string {
	home, _ := os.UserHomeDir()
	return append(filepath.SplitList(os.Getenv("PATH")),
		filepath.Join(home, ".local/bin"), filepath.Join(home, "bin"), filepath.Join(home, ".local/share/mise/shims"),
		"/bin", "/usr/bin", "/usr/local/bin", "/opt/homebrew/bin", "/snap/bin")
}

func onThisHost(name string) bool {
	for _, dir := range toolFolders() {
		path := standin.Named(filepath.Join(dir, name))
		if real, err := filepath.EvalSymlinks(path); err != nil || isThisProgram(real) {
			continue
		}
		if info, err := os.Stat(path); err == nil && info.Mode().IsRegular() && (exe != "" || info.Mode()&0o111 != 0) {
			return true
		}
	}
	return false
}

func isThisProgram(path string) bool {
	self, err := os.Executable()
	if err != nil {
		return false
	}
	a, errA := os.Stat(self)
	b, errB := os.Stat(path)
	return errA == nil && errB == nil && os.SameFile(a, b)
}

// tidy removes the folders of sessions that have not started, resumed or been compacted
// for a month, and the programs of other versions that no session links to any more. One
// that came today may be of an update whose first session is about to start. A
// session older than that only loses the check when a script runs: its commands are
// still read.
func tidy(sessions, self string) {
	folderOf := func(program string) string { // whatever links lead to it
		if real, err := filepath.EvalSymlinks(program); err == nil {
			program = real
		}
		return filepath.Dir(program)
	}
	used := map[string]bool{folderOf(self): true}
	entries, _ := os.ReadDir(sessions)
	for _, entry := range entries {
		folder := filepath.Join(sessions, entry.Name())
		info, err := os.Stat(filepath.Join(folder, envNote))
		if err == nil && time.Since(info.ModTime()) > 30*24*time.Hour {
			os.RemoveAll(folder)
		} else if to, err := os.Readlink(filepath.Join(folder, links, "rm")); err == nil {
			used[folderOf(to)] = true
		}
	}
	programs, _ := filepath.Glob(filepath.Join(filepath.Dir(sessions), "*", filepath.Base(self)))
	for _, program := range programs {
		if info, err := os.Stat(program); err == nil && time.Since(info.ModTime()) > 24*time.Hour && !used[folderOf(program)] {
			os.Remove(program)
			os.Remove(filepath.Dir(program))
		}
	}
}

// Ways a command can stop finding the stand-in under the name rm: changing PATH, or giving
// the name another meaning.
var mayMoveRm = regexp.MustCompile(`\b(PATH|BASH_CMDS|BASH_ALIASES|hash|alias|enable)\b|\brm\s*\(|\bfunction\s+rm\b`)

var (
	namesRm = regexp.MustCompile(`\brm\b`)
	rmFile  = regexp.MustCompile(`/rm\b|\b(?:busy|toy)box\b|(?:\b(?:which|whence|type)|\s-\w+)\s+rm\b`) // cp "$(command -v rm)" there
	// The commands of bash and zsh themselves, less the ones that only read or print.
	ownCommands = set(`hash alias enable command builtin exec eval . source trap export declare typeset local readonly read printf mapfile
		readarray unset getopts set shopt let wait jobs fc bind history compgen complete compopt autoload emulate functions noglob nocorrect
		print private float integer rehash repeat setopt unalias unfunction unhash unsetopt vared zle zmodload zparseopts zstyle sched`)
	setsNamed = set("read mapfile readarray unset getopts trap export declare typeset local readonly")
)

// movesRm reports a command that may do so. Any mention counts, except where the parsed
// command shows that it stays a word: in a comment, a file name, the name of a variable,
// or what another program is given.
func movesRm(command string) bool {
	if !mayMoveRm.MatchString(joinParts.Replace(command)) {
		return false
	}
	file, err := syntax.NewParser(syntax.Variant(syntax.LangBash), syntax.KeepComments(true)).Parse(strings.NewReader(command), "")
	if err != nil {
		return true
	}
	bare := func(node syntax.Node) string {
		return joinParts.Replace(command[node.Pos().Offset():node.End().Offset()])
	}
	// fixed reports a word that is what it says, with nothing in it to run or fill in.
	fixed := func(word *syntax.Word) bool {
		plain := true
		syntax.Walk(word, func(node syntax.Node) bool {
			switch node.(type) {
			case *syntax.ParamExp, *syntax.CmdSubst, *syntax.ProcSubst, *syntax.ArithmExp, *syntax.ExtGlob, *syntax.BraceExp:
				plain = false
			}
			single, _ := node.(*syntax.SglQuoted)
			double, _ := node.(*syntax.DblQuoted)
			plain = plain && (single == nil || !single.Dollar) && (double == nil || !double.Dollar) // $'\x65xport'
			return plain
		})
		text := bare(word)
		return plain && (text == "[" || !strings.ContainsAny(text, "{*?[~"))
	}
	// aFile reports a name in quotes with a / in it, "$BIN/tool": no command of the shell.
	aFile := func(word *syntax.Word) bool {
		quoted, ok := word.Parts[0].(*syntax.DblQuoted)
		return ok && len(word.Parts) == 1 && !quoted.Dollar && !strings.Contains(bare(word), "@") && slices.ContainsFunc(quoted.Parts, func(part syntax.WordPart) bool {
			text, ok := part.(*syntax.Lit)
			return ok && strings.Contains(text.Value, "/")
		})
	}
	functions := map[string]bool{}
	hidden := false  // the shell runs a text, or sets a variable, that is not written out here
	ownHome := false // the command sets HOME
	syntax.Walk(file, func(node syntax.Node) bool {
		switch x := node.(type) {
		case *syntax.FuncDecl:
			functions[x.Name.Value] = true
		case *syntax.Assign:
			hidden = hidden || x.Name == nil && x.Value != nil && !fixed(x.Value) // export "$x"
			ownHome = ownHome || x.Name != nil && x.Name.Value == "HOME"
		case *syntax.DeclClause:
			for _, arg := range x.Args {
				option := ""
				if arg.Name == nil && arg.Value != nil {
					option = bare(arg.Value)
				}
				hidden = hidden || strings.HasPrefix(option, "-") && strings.Contains(option, "n") // declare -n p=PATH
			}
		case *syntax.CallExpr:
			args := x.Args
			for len(args) > 1 && (bare(args[0]) == "command" || bare(args[0]) == "builtin" || strings.HasPrefix(bare(args[0]), "-")) {
				args = args[1:]
			}
			if len(args) == 0 {
				break
			}
			name, rest := bare(args[0]), args[1:]
			filled := slices.ContainsFunc(rest, func(word *syntax.Word) bool { return !fixed(word) })
			hidden = hidden || name == "eval" || name == "source" || name == "." || setsNamed[name] && filled ||
				name == "printf" && len(rest) > 1 && !fixed(rest[1]) && (bare(rest[0]) == "-v" || !fixed(rest[0])) ||
				!fixed(args[0]) && !aFile(args[0])
		}
		return !hidden
	})
	if hidden {
		return true
	}
	left := []byte(command)
	scoped := map[*syntax.Assign]bool{}
	drop := func(node syntax.Node) {
		for i := node.Pos().Offset(); i < node.End().Offset(); i++ {
			left[i] = ' '
		}
	}
	// dropWord leaves what a substitution in the word runs.
	var dropWord func(parts []syntax.WordPart)
	dropWord = func(parts []syntax.WordPart) {
		for _, part := range parts {
			switch x := part.(type) {
			case *syntax.CmdSubst, *syntax.ProcSubst:
			case *syntax.DblQuoted:
				dropWord(x.Parts)
			case *syntax.Lit, *syntax.SglQuoted:
				drop(x)
			case *syntax.ParamExp:
				if x.Exp == nil && x.Index == nil && x.Slice == nil && x.Repl == nil { // $PATH, only read
					drop(x)
				}
			}
		}
	}
	syntax.Walk(file, func(node syntax.Node) bool {
		switch x := node.(type) {
		case *syntax.Comment:
			drop(x)
		case *syntax.ParamExp: // $hash
			if x.Param != nil && x.Param.Value != "PATH" && !strings.HasPrefix(x.Param.Value, "BASH_") {
				drop(x.Param)
			}
		case *syntax.DeclClause:
			for _, arg := range x.Args {
				scoped[arg] = x.Variant.Value != "export" // local PATH starts from nothing
			}
		case *syntax.TestClause:
			syntax.Walk(x, func(node syntax.Node) bool {
				if word, ok := node.(*syntax.Word); ok {
					dropWord(word.Parts)
				}
				return true
			})
		case *syntax.CaseItem:
			for _, word := range x.Patterns {
				dropWord(word.Parts)
			}
		case *syntax.Assign:
			switch {
			case x.Name == nil:
			case x.Name.Value != "PATH" && !strings.HasPrefix(x.Name.Value, "BASH_"): // hash=1
				drop(x.Name)
			case x.Name.Value == "PATH" && !scoped[x] && (x.Append || x.Naked || keepsPath(x.Value) && !ownHome && !rmFile.MatchString(command)):
				drop(x)
			}
		case *syntax.Stmt:
			var given []*syntax.Word // what the program this starts is handed
			call, ok := x.Cmd.(*syntax.CallExpr)
			started := ok && len(call.Args) > 0 && (fixed(call.Args[0]) || aFile(call.Args[0])) && !functions[bare(call.Args[0])]
			if started {
				name := bare(call.Args[0])
				given = call.Args[1:]
				started = !ownCommands[name] || name == "printf" && len(given) > 0 && fixed(given[0]) && !strings.HasPrefix(bare(given[0]), "-")
			}
			for _, r := range x.Redirs {
				switch {
				case r.Hdoc != nil:
					given = append(slices.Clip(given), r.Hdoc)
				case r.Op == syntax.WordHdoc:
					given = append(slices.Clip(given), r.Word)
				case r.Word != nil:
					dropWord(r.Word.Parts)
				}
			}
			// With an rm in it, it may be a script that moves the name and then uses it.
			if started && !slices.ContainsFunc(given, func(word *syntax.Word) bool { return namesRm.MatchString(bare(word)) }) {
				for _, word := range given {
					dropWord(word.Parts)
				}
			}
		}
		return true
	})
	return mayMoveRm.MatchString(joinParts.Replace(string(left)))
}

// keepsPath reports a new PATH that has the old one, with no folder ahead of it that holds
// an rm: "$HOME/go/bin:$PATH".
func keepsPath(value *syntax.Word) bool {
	if value == nil {
		return false
	}
	parts := value.Parts
	if len(parts) == 1 {
		if quoted, ok := parts[0].(*syntax.DblQuoted); ok {
			parts = quoted.Parts
		}
	}
	ahead := ""
	for _, part := range parts {
		switch x := part.(type) {
		case *syntax.Lit:
			ahead += x.Value
		case *syntax.ParamExp:
			switch {
			case plainParam(x, "HOME"):
				ahead += os.Getenv("HOME")
			case plainParam(x, "PATH"):
				return !slices.ContainsFunc(strings.Split(strings.TrimSuffix(ahead, ":"), ":"), func(dir string) bool {
					if strings.HasPrefix(dir, "~/") {
						dir = os.Getenv("HOME") + dir[1:]
					}
					_, err := os.Stat(filepath.Join(dir, "rm"))
					return ahead != "" && (err == nil || !filepath.IsAbs(dir))
				})
			default:
				return false
			}
		default:
			return false
		}
	}
	return false
}

// otherVersion reports this program as another version of the plugin has it. After an
// update, a session keeps the links it started with, and they check a removal just as well.
func otherVersion(real string) bool {
	self, err := os.Executable()
	data, errData := filepath.EvalSymlinks(os.Getenv("CLAUDE_PLUGIN_DATA"))
	return err == nil && errData == nil && filepath.Base(real) == filepath.Base(self) && filepath.Dir(filepath.Dir(real)) == data
}

// standInComing says whether an rm that this command runs will reach the stand-in: the
// session's shells still find it first, and the command does not change that.
func standInComing(session, command string) bool {
	folder := sessionFolder(session)
	if folder == "" || os.Getenv("HOV_GUARD_RM") == "off" || movesRm(command) {
		return false
	}
	standIn := filepath.Join(folder, links, "rm")
	if real, err := filepath.EvalSymlinks(standIn + exe); err != nil || !isThisProgram(real) && !otherVersion(real) {
		return false
	}
	note, err := os.ReadFile(filepath.Join(folder, envNote))
	if err != nil {
		return false
	}
	// Claude Code keeps a file for each hook that sets variables, and every shell of the
	// session loads them all. Another one may put a folder ahead of this one, so ours is
	// loaded first here, whatever the real order is.
	ours := string(note)
	args := []string{"--noprofile", "--norc", "-c", `for f; do . "$f"; done >/dev/null 2>&1; type -P rm`, "bash", ours}
	others, _ := filepath.Glob(filepath.Join(filepath.Dir(ours), "*.sh"))
	for _, other := range others {
		if other != ours {
			args = append(args, other)
		}
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	found, err := exec.CommandContext(ctx, host.Shell(), os.Handed(args)...).Output()
	return err == nil && strings.TrimSpace(string(found)) == standIn
}
