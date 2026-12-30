package main

import (
	"path"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
)

// An assessment describes syntax, not authorization. Keep independent reasons:
// a destructive call does not explain away a second, unresolved effect.
type assessment struct {
	Assessment string   `json:"assessment"`
	Loss       []string `json:"loss,omitempty"`
	Review     []string `json:"review,omitempty"`
	strictSQL  bool     // --decide requires a complete target list; --assess keeps the wider signal.

	scratch func(file string) bool // a database file that nothing is kept in, nil when nobody can say
	sent    func(named bool) bool  // see decider.goesAway, nil when nobody can say

	far     bool     // it goes to a server on another machine, or nobody can say
	reads   []string // the files of SQL it is told to run
	streams bool     // it runs what it reads from standard input

	inside []string       // what docker exec runs, when it is not a SQL client
	fed    shellInputData // and what that reads
}

func (a *assessment) loss(reason string) {
	if !slices.Contains(a.Loss, reason) {
		a.Loss = append(a.Loss, reason)
	}
}

func (a *assessment) review(reason string) {
	if !slices.Contains(a.Review, reason) {
		a.Review = append(a.Review, reason)
	}
}

func assess(cmd string) (a assessment) {
	// Never expose a panic containing source tokens on the batch channel.
	defer func() {
		if recover() != nil {
			a = assessment{Assessment: "review", Review: []string{"analysis_error"}}
		}
	}()
	if len(cmd) > 256<<10 {
		a.review("size")
	} else if inspect(cmd, syntax.LangBash, true, &a).Shape == "unknown" {
		a.review("parse")
	}
	slices.Sort(a.Loss)
	slices.Sort(a.Review)
	switch {
	case len(a.Loss) > 0:
		a.Assessment = "loss"
	case len(a.Review) > 0:
		a.Assessment = "review"
	default:
		a.Assessment = "routine"
	}
	return a
}

func (a *assessment) redirect(r *syntax.Redirect, truncateOnly bool) {
	out, writes := fileOutput(r)
	if !writes {
		switch r.Op {
		case syntax.DplOut, syntax.Hdoc, syntax.DashHdoc:
			// The walk still inspects substitutions in expanding heredocs.
		case syntax.RdrIn:
			if _, fixed := literal(r.Word.Parts, false); !fixed {
				a.review("input")
			}
		default:
			a.review("input")
		}
		return
	}
	switch {
	case out.Target == "dynamic" || out.Mode == "ambiguous":
		a.review("dynamic_output")
		if out.Mode != "ambiguous" && protected(homePath(r.Word.Parts)) {
			a.loss("protected_write")
		}
	case out.Target == "null":
		return
	default:
		name, _ := literal(r.Word.Parts, false)
		switch {
		case protected(name):
			a.loss("protected_write")
		case out.Mode == "clobber" || truncateOnly && out.Mode == "truncate":
			a.loss("overwrite")
		default:
			a.review("output")
		}
	}
}

func leadingParamSuffix(parts []syntax.WordPart, name string) (string, bool) {
	if len(parts) == 0 {
		return "", false
	}
	first, rest := parts[0], parts[1:]
	var quoted []syntax.WordPart
	if q, ok := first.(*syntax.DblQuoted); ok && !q.Dollar && len(q.Parts) > 0 {
		first, quoted = q.Parts[0], q.Parts[1:]
	}
	p, ok := first.(*syntax.ParamExp)
	if !ok || !plainParam(p, name) {
		return "", false
	}
	inside, fixed := literal(quoted, true)
	outside, tailFixed := literal(rest, false)
	suffix := inside + outside
	if host.Windows {
		suffix = strings.ReplaceAll(suffix, `\`, "/")
	}
	return suffix, fixed && tailFixed
}

// Recognize a home spelling without resolving it. Keep the suffix relative:
// $HOME/etc is not /etc. Other variables and computed leaves stay unknown.
func homePath(parts []syntax.WordPart) string {
	if len(parts) == 0 {
		return ""
	}
	var suffix string
	var fixed bool
	if lit, ok := parts[0].(*syntax.Lit); ok && strings.HasPrefix(lit.Value, "~/") {
		rest := append([]syntax.WordPart{&syntax.Lit{Value: lit.Value[1:]}}, parts[1:]...)
		suffix, fixed = literal(rest, false)
	} else {
		suffix, fixed = leadingParamSuffix(parts, "HOME")
	}
	if !fixed || !strings.HasPrefix(suffix, "/") {
		return ""
	}
	return "." + suffix
}

// Only add evidence. The regular walk still records assignment and dynamic
// output. Don't carry a value past another command, expansion or redirect.
func (a *assessment) assignedWrite(prev, next *syntax.Stmt) {
	if len(next.Redirs) == 0 || prev.Background || prev.Coprocess || prev.Negated || len(prev.Redirs) != 0 {
		return
	}
	set, ok := prev.Cmd.(*syntax.CallExpr)
	if !ok || len(set.Args) != 0 || len(set.Assigns) != 1 {
		return
	}
	v := set.Assigns[0]
	if v.Name == nil || v.Append || v.Index != nil || v.Value == nil || !stableName(v.Name.Value) {
		return
	}
	if next.Cmd != nil {
		call, ok := next.Cmd.(*syntax.CallExpr)
		if !ok || len(call.Assigns) != 0 {
			return
		}
		for _, arg := range call.Args {
			if _, fixed := literal(arg.Parts, false); !fixed {
				return
			}
		}
	}
	r := next.Redirs[0]
	if out, writes := fileOutput(r); !writes || out.Mode == "ambiguous" {
		return
	}
	base, fixed := literal(v.Value.Parts, false)
	if !fixed {
		return
	}
	suffix, match := leadingParamSuffix(r.Word.Parts, v.Name.Value)
	if !match {
		return
	}
	if _, unquoted := r.Word.Parts[0].(*syntax.ParamExp); unquoted && strings.ContainsAny(base, " \t\n*?[\\") {
		return // Field splitting or globbing can change the filename.
	}
	dest := base + suffix
	if dest != "/dev/null" && protected(dest) {
		a.loss("protected_write")
	}
}

func protected(name string) bool {
	for _, prefix := range []string{"/etc/", "/boot/", "/usr/", "/var/lib/", "/dev/", "/sys/", "/proc/"} {
		if strings.HasPrefix(name, prefix) {
			return true
		}
	}
	switch path.Base(name) {
	case ".bashrc", ".zshrc", ".profile", ".gitconfig":
		return true
	}
	return sensitiveFile(name)
}

func sensitiveFile(name string) bool {
	switch path.Base(name) {
	case ".env", ".netrc", "authorized_keys":
		return true
	}
	return strings.Contains("/"+name, "/.ssh/") || strings.Contains("/"+name, "/.git/")
}

func (a *assessment) statement(st *syntax.Stmt, shell bool, body *report, pipe *syntax.Stmt) {
	if st.Background || st.Coprocess {
		a.review("control")
	}
	// A bare redirect or ':' explicitly truncates without producing content.
	call, simple := st.Cmd.(*syntax.CallExpr)
	truncateOnly := st.Cmd == nil
	if simple && len(call.Args) > 0 {
		name, _ := literal(call.Args[0].Parts, false)
		truncateOnly = name == ":"
	}
	for _, r := range st.Redirs {
		a.redirect(r, truncateOnly)
	}
	switch st.Cmd.(type) {
	case nil, *syntax.BinaryCmd, *syntax.Block, *syntax.Subshell:
		// The same walk visits every component, including both sides of pipes.
	case *syntax.CallExpr:
		if len(call.Assigns) != 0 || len(call.Args) == 0 {
			a.review("assignment")
		}
		if shell {
			if body == nil || body.Shape == "unknown" {
				a.review("shell")
			}
			for _, w := range call.Args[1:] {
				if _, fixed := literal(w.Parts, false); !fixed {
					a.review("expansion")
				}
			}
			return
		}
		if len(call.Args) > 0 {
			a.command(call.Args, shellInputData{st.Redirs, pipe})
		}
	default:
		a.review("control")
	}
}

// NUL is rejected before parsing. Keep dynamic arguments in position so that
// later words cannot silently become a subcommand or option value.
const dynamic = "\x00"

func (a *assessment) command(words []*syntax.Word, input shellInputData) {
	argv := make([]string, len(words))
	for i, w := range words {
		value, fixed := literal(w.Parts, false)
		if !fixed {
			value = dynamic
			if i > 0 {
				a.review("expansion")
			}
		}
		argv[i] = value
	}
	for len(argv) > 0 {
		name, args := argv[0], argv[1:]
		tool := path.Base(name)
		if standard(name) && len(args) == 1 && (args[0] == "--help" || args[0] == "--version") {
			switch tool {
			case "rm", "rmdir", "unlink", "cp", "mv", "dd", "tee", "truncate":
				return
			}
		}
		if isSQLClient(tool) {
			a.sql(tool, args, input)
			return
		}
		switch tool {
		case dynamic, "":
			a.review("dispatch")
		case "sudo", "command", "env", "exec", "nohup":
			a.review("wrapper")
			if tool == "sudo" && len(args) > 0 && args[0] == "-n" {
				args = args[1:]
			}
			if tool == "env" {
				for len(args) > 0 && strings.Contains(args[0], "=") && !strings.HasPrefix(args[0], "-") {
					args = args[1:]
				}
			}
			if len(args) > 0 && args[0] == "--" {
				args = args[1:]
			}
			argv = args
			continue
		case "rm", "rmdir", "unlink", "trash":
			a.loss("removal")
		case "shred", "truncate", "mkfs", "mkfs.ext4", "mkfs.xfs", "wipefs":
			a.loss("overwrite")
		case "find":
			if !standard(name) {
				a.review("dispatch")
			}
			a.find(args)
		case "cp", "mv", "dd", "tee":
			a.destination(tool, args, words[len(words)-len(args):])
		case "git":
			if !standard(name) {
				a.review("dispatch")
			}
			a.git(args)
		case "rsync":
			opts := options(args)
			dry := slices.Contains(opts, "--dry-run") || slices.ContainsFunc(opts, func(arg string) bool {
				return shortFlag(arg, "n") && strings.Trim(arg[1:], "avzrnP") == ""
			})
			if !dry && slices.Contains(opts, "--delete") {
				a.loss("removal")
			} else {
				a.review("output")
			}
		case "docker", "docker-compose":
			a.docker(tool, args, input)
		case "terraform", "tofu", "hcloud", "kubectl", "helm", "aws":
			a.infrastructure(tool, args)
		case "sh", "bash", "dash", "zsh", "ksh", "eval", "source", ".", "xargs", "python", "python3", "node", "perl", "ruby", "php":
			a.review("interpreter")
		default:
			if !standard(name) || !routine(path.Base(name), args) {
				a.review("unmodeled")
			}
		}
		return
	}
}

func standard(name string) bool {
	base := path.Base(name)
	return name == base || name == "/bin/"+base || name == "/usr/bin/"+base
}

func (a *assessment) find(args []string) {
	for i := 0; i < len(args); i++ {
		switch args[i] {
		case "-delete":
			a.loss("removal")
		case "-print", "-print0", "-depth", "-xdev", "-a", "-o", "-prune":
		case "-name", "-iname", "-path", "-type", "-maxdepth", "-mindepth", "-newer", "-anewer", "-cnewer", "-samefile":
			i++ // The next token is data, even if it looks like an action.
			if i == len(args) {
				a.review("unmodeled")
			}
		default:
			if strings.HasPrefix(args[i], "-") {
				a.review("unmodeled")
			}
		}
	}
}

// Named output consumers do not all truncate. Only infer a positional copy
// target when the options are understood: cp -t DIR ends in a source.
func (a *assessment) destination(tool string, args []string, words []*syntax.Word) {
	switch tool {
	case "cp", "mv":
		force, noClobber, positional := false, false, true
		operands, dest, afterDash := 0, "", false
		for i, arg := range args {
			if !afterDash && len(arg) > 1 && arg[0] == '-' {
				switch {
				case arg == "--":
					afterDash = true
				case arg == "--force", arg == "--remove-destination":
					force = true
				case arg == "--no-clobber", arg == "--update=none":
					noClobber = true
				case strings.Trim(arg[1:], "afnprRTv") == "":
					force = force || strings.Contains(arg, "f")
					noClobber = noClobber || strings.Contains(arg, "n")
				default:
					positional = false
				}
				continue
			}
			operands++
			dest = arg
			if arg == dynamic {
				dest = homePath(words[i].Parts)
				if !afterDash && dest == "" {
					positional = false // Could expand to an option.
				}
			}
		}
		if noClobber {
			break
		}
		// A directory like /etc can receive a file. Moving onto the null
		// device can replace it rather than just discarding the bytes.
		if positional && operands >= 2 && !(tool == "cp" && dest == "/dev/null") && protected(dest+"/") {
			a.loss("protected_write")
		}
		if force {
			a.loss("overwrite")
			return
		}
	case "dd":
		for _, arg := range args {
			if name, ok := strings.CutPrefix(arg, "of="); ok && name != "" && name != "/dev/null" {
				a.loss("overwrite")
				return
			}
		}
	case "tee":
		if slices.Contains(args, dynamic) {
			a.review("dynamic_output")
			return
		}
		operands, named := false, false
		for _, arg := range args {
			switch {
			case !operands && arg == "--":
				operands = true
			case !operands && strings.HasPrefix(arg, "-"):
				if arg != "-i" && arg != "--ignore-interrupts" {
					a.review("output")
					return
				}
			case arg != "/dev/null":
				named = true
			}
		}
		if named {
			a.loss("overwrite")
			return
		}
	}
	a.review("output")
}

func routine(name string, args []string) bool {
	switch name {
	case ":", "pwd", "true", "false", "echo", "cat", "head", "tail", "ls", "wc", "stat", "readlink", "basename", "dirname", "uname", "id", "whoami", "du", "df", "cut", "tr", "grep", "fgrep", "egrep", "sha256sum":
		return true
	case "printf":
		if len(args) == 0 || strings.HasPrefix(args[0], "-v") {
			return false
		}
		if args[0] == "--" {
			args = args[1:]
		}
		// A Bash %n conversion writes to a variable. Only recognize simple
		// formats here, not arbitrary width, precision or conversion syntax.
		if len(args) == 0 {
			return false
		}
		format := args[0]
		for {
			_, after, found := strings.Cut(format, "%")
			if !found {
				return true
			}
			if len(after) == 0 || !strings.ContainsRune("%sqbdixXuc", rune(after[0])) {
				return false
			}
			format = after[1:]
		}
	case "date":
		return len(args) == 0 || len(args) == 1 && (args[0] == "-u" || strings.HasPrefix(args[0], "+"))
	case "rg":
		// A value-taking option can consume '--'. Do not stop scanning there.
		for _, arg := range args {
			if !strings.HasPrefix(arg, "-") {
				continue
			}
			switch arg {
			case "--", "--files", "--hidden", "--fixed-strings", "--files-with-matches", "--line-number", "--no-heading", "--stats", "--count", "--version", "--help":
			default:
				if strings.Trim(arg[1:], "FinlwcsSxvgemABC0123456789") != "" {
					return false
				}
			}
		}
		return true
	case "sort", "uniq", "file", "diff":
		flags := map[string]string{"sort": sortShortFlags, "uniq": "cdiu", "file": "biL", "diff": "abBiqrsuw"}
		operands := 0
		parsing := true
		for _, arg := range args {
			switch {
			case parsing && arg == "--":
				parsing = false
			case parsing && strings.HasPrefix(arg, "-") && arg != "-":
				if strings.Trim(arg[1:], flags[name]) != "" {
					return false
				}
			default:
				operands++
			}
		}
		// uniq's second operand is an output file.
		return name != "uniq" || operands < 2
	}
	return false
}

func options(args []string) []string {
	if i := slices.Index(args, "--"); i >= 0 {
		return args[:i]
	}
	return args
}

// Only consume known global options. A context or a resource named "delete"
// is not a verb. Never infer the contents of a plan from its filename.
func (a *assessment) infrastructure(tool string, args []string) {
	if infrastructureRemoval(tool, args) {
		a.loss("infrastructure")
	} else {
		a.review("infrastructure")
	}
}

func infrastructureRemoval(tool string, args []string) bool {
	for len(args) > 0 && strings.HasPrefix(args[0], "-") {
		flag, _, attached := strings.Cut(args[0], "=")
		switch flag {
		case "-chdir", "--context", "--kube-context", "-n", "--namespace", "--profile", "--region", "--endpoint-url":
		default:
			return false
		}
		args = args[1:]
		if !attached && len(args) > 0 {
			args = args[1:]
		}
	}
	if len(args) == 0 {
		return false
	}
	verb, opts := args[0], options(args[1:])
	switch tool {
	case "terraform", "tofu":
		destroy := slices.Contains(opts, "-destroy") || slices.Contains(opts, "-destroy=true")
		return verb == "destroy" || verb == "apply" && destroy
	case "hcloud":
		return verb == "server" && len(opts) > 0 && opts[0] == "delete"
	case "kubectl":
		return verb == "delete" && !slices.Contains(opts, "--dry-run=client") && !slices.Contains(opts, "--dry-run=server")
	case "helm":
		return (verb == "uninstall" || verb == "delete") && !slices.Contains(opts, "--dry-run")
	case "aws":
		return verb == "s3" && len(opts) > 0 && (opts[0] == "rb" || opts[0] == "rm") && !slices.Contains(opts, "--dryrun")
	}
	return false
}
