package main

import (
	"errors"
	"io/fs"
	"path"
	"regexp"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

// The shell can replace these values even between adjacent commands.
func stableName(name string) bool {
	switch name {
	case "_", "LINENO", "RANDOM", "SRANDOM", "SECONDS", "EPOCHSECONDS", "EPOCHREALTIME",
		"PIPESTATUS", "FUNCNAME", "GROUPS", "DIRSTACK", "HISTCMD", "BASHPID", "PPID", "UID", "EUID":
		return false
	}
	return !strings.HasPrefix(name, "BASH_")
}

const sortShortFlags = "bdfghinruV"

type fileWord struct{ param, text string }

func comparableFile(w *syntax.Word) (fileWord, bool) {
	if s, fixed := literal(w.Parts, false); fixed {
		// Two different expansions in a rebuilt shell script can have the same placeholder.
		if s == "" || strings.ContainsRune(s, elsewhere) || strings.HasSuffix(s, "/") || path.Base(s) == "." || path.Base(s) == ".." {
			return fileWord{}, false
		}
		// A symlink can change the meaning of '..'. Preserve a leading double slash too.
		if !strings.Contains("/"+s, "/../") && !strings.HasPrefix(s, "//") {
			s = path.Clean(s)
		}
		return fileWord{text: s}, s != "/dev/null"
	}
	if len(w.Parts) == 0 {
		return fileWord{}, false
	}
	q, ok := w.Parts[0].(*syntax.DblQuoted)
	if !ok || len(q.Parts) == 0 {
		return fileWord{}, false
	}
	p, ok := q.Parts[0].(*syntax.ParamExp)
	if !ok || p.Param == nil || !stableName(p.Param.Value) || strings.ContainsAny(p.Param.Value, "@*?#$!-") {
		return fileWord{}, false
	}
	suffix, ok := leadingParamSuffix(w.Parts, p.Param.Value)
	return fileWord{p.Param.Value, suffix}, ok
}

// Unlike the offline protected_write signal, this requires a file open
// that truncates. Don't infer a destination from an arbitrary variable.
func (d *decider) sensitiveTruncation(r *syntax.Redirect, sh *shell) bool {
	out, ok := fileOutput(r)
	if !ok || (out.Mode != "truncate" && out.Mode != "clobber") {
		return false
	}
	parts := unslashed(r.Word.Parts)
	name, fixed := literal(parts, false)
	if !fixed {
		name = homePath(parts)
	}
	up := strings.Contains("/"+name+"/", "/../") // through a link that leads anywhere
	if name == "" || strings.ContainsRune(name, elsewhere) || strings.HasSuffix(name, "/") {
		return false
	}
	if fixed && !path.IsAbs(name) {
		if sh.cwd == "" && within(sh.fresh, name) != "" {
			return false // in a folder this script made
		}
		name = path.Join(sh.cwd, name)
	} else {
		name = path.Clean(name)
	}
	// Nothing there to erase. A new Git file or key that is let in does more than hold text.
	there := name
	if !fixed && d.homeVar != "" && !d.homeless {
		there = path.Join(d.homeVar, name)
	}
	if _, err := os.Lstat(there); path.IsAbs(there) && errors.Is(err, fs.ErrNotExist) {
		if fixed && (d.plugin || path.Base(name) == ".env") || !up && !takesEffect(there) && !replaces.MatchString(d.typed) {
			return false
		}
	}
	// A linked worktree's .git is itself a file.
	switch path.Base(name) {
	case ".git", ".git-credentials", ".pgpass":
		return true
	}
	return sensitiveFile(name)
}

// replaces finds a command that can put another file where there is none yet.
var replaces = regexp.MustCompile(`\b(?:ln|mv|cp|link|install|rename|rsync)\b`)

// takesEffect reports a file of Git's own, or one that SSH acts on by its name alone.
func takesEffect(name string) bool {
	if strings.Contains(name, "/.git/") {
		return true
	}
	switch path.Base(name) {
	case ".git", "authorized_keys", "authorized_keys2":
		return true
	case "config", "rc", "environment":
		return path.Base(path.Dir(name)) == ".ssh"
	}
	return false
}

type fileAccess uint8

const (
	fileRead fileAccess = iota
	fileTruncate
)

type fileUses map[fileWord]fileAccess
type pipelineFiles map[*syntax.Stmt]fileUses

func (files fileUses) conflict(w *syntax.Word, access fileAccess) bool {
	key, ok := comparableFile(w)
	if !ok {
		return false
	}
	prev, found := files[key]
	files[key] = access
	return found && prev != access
}

func (p pipelineFiles) overlaps(st *syntax.Stmt) bool {
	files := p[st]
	delete(p, st)
	bin, binary := st.Cmd.(*syntax.BinaryCmd)
	pipe := binary && (bin.Op == syntax.Pipe || bin.Op == syntax.PipeAll)
	if files == nil {
		if !pipe && len(st.Redirs) == 0 {
			return false
		}
		files = make(fileUses)
	}
	if pipe {
		p[bin.X], p[bin.Y] = files, files
	}
	var group []*syntax.Stmt
	switch cmd := st.Cmd.(type) {
	case *syntax.Subshell:
		group = cmd.Stmts
	case *syntax.Block:
		group = cmd.Stmts
	}
	if len(group) == 1 {
		if call, ok := group[0].Cmd.(*syntax.CallExpr); ok && len(call.Assigns) == 0 {
			p[group[0]] = files
		}
	}
	for _, r := range st.Redirs {
		if r.Op == syntax.RdrIn && files.conflict(r.Word, fileRead) {
			return true
		}
		out, ok := fileOutput(r)
		if ok && (out.Mode == "truncate" || out.Mode == "clobber") && files.conflict(r.Word, fileTruncate) {
			return true
		}
	}
	return files.readsTruncatedFile(st)
}

func (files fileUses) readsTruncatedFile(st *syntax.Stmt) bool {
	call, ok := st.Cmd.(*syntax.CallExpr)
	if !ok || len(call.Args) == 0 {
		return false
	}
	name, fixed := literal(call.Args[0].Parts, false)
	if !fixed || !standard(name) {
		return false
	}
	for _, input := range filterInputs(path.Base(name), call.Args[1:]) {
		if s, fixed := literal(input.Parts, false); fixed && s == "-" {
			continue // stdin, unlike the file ./-
		}
		if files.conflict(input, fileRead) {
			return true
		}
	}
	return false
}

// GNU utilities can process --help or --version after a filename. Validate
// every option before sharing any input with the other pipeline members.
func filterInputs(name string, args []*syntax.Word) []*syntax.Word {
	var flags string
	var program bool
	switch name {
	case "cat":
		flags = "AbensTuvEt"
	case "sort":
		flags = sortShortFlags
	case "uniq":
		flags = "cdiu"
	case "wc":
		flags = "cmlwL"
	case "head", "tail":
		flags = "qv"
	case "grep":
		flags, program = "EFGPivnxwoh", true
	case "sed":
		flags, program = "nEr", true
	case "awk":
		program = true
	case "jq":
		flags, program = "cersSR", true
	default:
		return nil
	}
	var inputs []*syntax.Word
	options := true
	for i := 0; i < len(args); i++ {
		arg := args[i]
		s, fixed := literal(arg.Parts, false)
		if options && fixed && s != "-" && strings.HasPrefix(s, "-") {
			switch {
			case s == "--":
				options = false
			case (name == "head" || name == "tail") && (s == "-n" || s == "-c") && i+1 < len(args):
				i++
				count, ok := literal(args[i].Parts, false)
				if !ok || count == "" || strings.Trim(count, "0123456789") != "" {
					return nil
				}
			case name == "grep" && (s == "-f" || s == "-e") && i+1 < len(args):
				i++
				program = false
				if s == "-f" {
					inputs = append(inputs, args[i])
				}
			case strings.Trim(s[1:], flags) != "":
				return nil
			}
			continue
		}
		if program {
			program = false
			continue
		}
		if name == "awk" && fixed {
			if key, _, assignment := strings.Cut(s, "="); assignment && syntax.ValidName(key) {
				continue
			}
		}
		inputs = append(inputs, arg)
	}
	if name == "uniq" && len(inputs) > 1 {
		inputs = inputs[:1] // The second argument names the output.
	}
	return inputs
}
