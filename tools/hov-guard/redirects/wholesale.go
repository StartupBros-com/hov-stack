package main

import (
	"cmp"
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// Losses that reach the home folder, a disk or a pool by another road than rm: moved
// away, its modes overwritten, deleted from inside Python or Node, or deleted on
// another machine over ssh or inside WSL.

// The folders a system cannot run without. Shorter than keep's own list on purpose: on
// a server /data, /srv/app and /var/www are ordinary folders, and mv and chmod do
// ordinary work in them.
var systemFolders = map[string]bool{"/": true, "/bin": true, "/boot": true, "/dev": true, "/etc": true, "/home": true,
	"/lib": true, "/lib64": true, "/proc": true, "/root": true, "/run": true, "/sbin": true, "/sys": true, "/usr": true,
	"/var": true, "/Users": true, "/System": true, "/Library": true}

// farHome stands for ~ on a machine that is not this one.
const farHome = "/home/~"

func wholeSystem(path string) bool {
	parent := filepath.Dir(path)
	if strings.ContainsAny(path, "*?[") && parent == "/" {
		for name := range systemFolders {
			if stands(path, name) {
				return true
			}
		}
	}
	return systemFolders[path] || parent == "/home" || parent == "/Users"
}

// farData reports a folder on another machine that is likely to be the only place its
// contents are: anything on mounted storage, a place servers keep data, and a folder at
// the top of one or of a home. What lies deeper there is mostly an old release or a
// build, unless its name says it holds data.
func farData(path string) bool {
	if slices.ContainsFunc([]string{"/mnt", "/media", "/Volumes", "/srv", "/data", "/var/lib", "/var/www"}, func(name string) bool { return stands(path, name) }) {
		return true
	}
	parts := strings.Split(path, "/")
	if len(parts) < 3 || keep.Disposable(path) || leftovers.MatchString(path) && parts[1] != "mnt" && parts[1] != "media" {
		return false
	}
	switch parts[1] {
	case "srv", "data", "opt", "var", "home", "Users":
		if (len(parts) > 3 || parts[1] == "opt" || parts[1] == "var") && dataFolder(filepath.Base(path)) && !madeAgain.MatchString(path) {
			return true
		}
	}
	if len(parts) == 5 && parts[1] == "var" && parts[2] == "lib" && dataNames[parts[3]] {
		return true // /var/lib/postgresql/17
	}
	switch parts[1] {
	case "mnt", "media", "Volumes":
		return true
	case "srv", "data":
		return len(parts) == 3
	case "home", "Users":
		return len(parts) == 4
	case "var":
		return len(parts) == 4 && (parts[2] == "lib" || parts[2] == "www" || parts[2] == "opt")
	}
	return false
}

// dataNames are what the folder with a service's data is called, wherever it lies.
var dataNames = map[string]bool{"data": true, "uploads": true, "backups": true, "db": true, "database": true, "storage": true, "media": true,
	"postgres": true, "postgresql": true, "pgdata": true, "mysql": true, "mariadb": true, "mongo": true, "mongodb": true, "redis": true, "minio": true, "volumes": true}

func dataFolder(name string) bool {
	name = strings.ToLower(name)
	if !strings.ContainsAny(name, "*?[") {
		of, ofData := strings.CutSuffix(name, "data") // postgres-data
		return dataNames[name] || ofData && dataNames[strings.TrimRight(of, "-_.")]
	}
	for known := range dataNames {
		if stands(name, known) {
			return true
		}
	}
	return false
}

// stands reports a path that is the name, or a pattern the name fits.
func stands(path, name string) bool {
	ok, _ := filepath.Match(path, name)
	return ok || path == name
}

// A pattern with one of these endings is for files that pile up: *.log, build-*.tgz.
var leftovers = regexp.MustCompile(`[*?\]][^/]*\.(?:log|out|err|tmp|pid|swp|pyc|zip|gz|tgz|xz|bz2|zst|tar|txt)$`)

// A folder with one of these over it holds copies, whatever its own name is.
var madeAgain = regexp.MustCompile(`/(?:coverage|\.npm|\.cache|_cacache|logs?|releases)/`)

// farRemoval judges a removal on another machine by its path alone.
func farRemoval(_ string, operands []string, onPurpose string) (v keep.Verdict) {
	asked := filepath.SplitList(onPurpose)
	for _, path := range operands {
		path = filepath.Clean(path)
		switch data := (keep.Verdict{Reason: keep.Outside, Path: path}); {
		case wholeSystem(path):
			return keep.Verdict{Reason: keep.System, Path: path, Fixed: true, Cleared: v.Cleared}
		case !farData(path):
		case slices.ContainsFunc(asked, func(name string) bool { return filepath.Clean(name) == path }):
			v.Cleared = append(v.Cleared, data)
		case v.Reason == "":
			v.Reason, v.Path = data.Reason, data.Path
		}
	}
	return v
}

var farDisk = regexp.MustCompile(`^/dev/(?:(?:sd|vd|xvd|hd)[a-z]+\d*|nvme\d+n\d+(?:p\d+)?|mmcblk\d+(?:p\d+)?|md\d+|dm-\d+|(?:mapper|disk|zvol)/.+)$`)

// Folders of /dev that hold something else than the volumes of a volume group.
var notGroups = map[string]bool{"shm": true, "fd": true, "pts": true, "net": true, "input": true, "bus": true, "char": true,
	"block": true, "snd": true, "dri": true, "vfio": true, "cpu": true, "usb": true, "hugepages": true, "mqueue": true}

func farDevice(path string) (block bool, busy string) {
	path = filepath.Clean(path)
	parts := strings.Split(path, "/")
	return farDisk.MatchString(path) || len(parts) == 4 && parts[1] == "dev" && !notGroups[parts[2]], ""
}

// remoteScript gives what ssh hands the other machine's shell: the words after the
// host, joined with spaces, as ssh joins them.
func remoteScript(args []string) (script string, ok bool) {
	for host := false; len(args) > 0; {
		arg := args[0]
		if len(arg) < 2 || arg[0] != '-' {
			if host {
				return strings.Join(args, " "), true
			}
			host, args, ok = true, args[1:], true
			continue
		}
		skip := 1
		// The letters of ssh's options that take a value: the rest of the word, or the
		// next one.
		if k := strings.IndexAny(arg[1:], "BbcDEeFIiJLlmOopQRSWw"); k == len(arg)-2 {
			skip = 2
		}
		args = args[min(skip, len(args)):]
	}
	return "", ok
}

// senders hand a command to a system of its own, where the stand-ins are not on PATH.
var senders = set("ssh tailscale vast-ssh wsl")

// sends reads the script a command runs on another machine or inside WSL, with the same rules
// and without looking at a disk there: a folder is judged by its path, and one that is not
// written out is left alone. It reports false for a command that sends none.
func (d *decider) sends(st *syntax.Stmt, run running, sh *shell) bool {
	args, over, cwd, script, ok := d.spelled(run), "ssh", farHome, "", false
	// behind gives what ssh makes of the words after --, where options of its own can stand first.
	behind := func(args []string) string {
		script, _ := remoteScript(append([]string{"host"}, args...))
		return script
	}
	switch run.name {
	case "ssh":
		if script, ok = remoteScript(args); !ok {
			return true
		}
	case "tailscale":
		for len(args) > 0 && strings.HasPrefix(args[0], "-") {
			if _, rest, valued := valueOption(args, "--socket"); valued {
				args = rest
			} else {
				args = args[1:]
			}
		}
		if ok = len(args) > 0 && args[0] == "ssh"; ok {
			script, ok = remoteScript(args[1:])
		}
	case "vast-ssh": // the number of a machine, and the command behind --
		if ok = len(args) > 0; ok {
			if args = args[1:]; len(args) > 0 && args[0] == "--" {
				args = args[1:]
			}
			script = behind(args)
		}
	case "gcloud":
		end := slices.Index(args, "--")
		if end < 0 {
			end = len(args)
		}
		if at := slices.Index(args[:end], "compute"); at >= 0 && at+1 < end && args[at+1] == "ssh" {
			script, ok = readLine(args[at+2:end], []string{"--command"}).value("--command"), true
			if script == "" && end < len(args) {
				script = behind(args[end+1:])
			}
		}
	case "fly", "flyctl":
		if l := readLine(args, []string{"-C", "--command", "-a", "--app", "-s", "--select", "-r", "--region", "-u", "--user", "--machine", "-c", "--config"}); len(l.words) > 1 && l.words[0] == "ssh" && l.words[1] == "console" {
			script, ok = l.value("-C", "--command"), true
		}
	case "wsl":
		over = run.name
		script, cwd, ok = insideWSL(args, run.cwd)
	}
	if ok && !run.piped {
		d.far(st, cmp.Or(strings.TrimSpace(script), "sh"), over, cwd, sh) // sh: the login shell, which reads what it is handed
	}
	return ok
}

// insideWSL gives what wsl hands the shell of a distribution, and the folder that starts in: the
// one wsl is called from, where Windows' C: is /mnt/c. It is false for a command that only
// manages distributions.
func insideWSL(args []string, cwd string) (script, in string, ok bool) {
	if in = cwd; host.Windows {
		if in = ""; onDrive.MatchString("/mnt" + cwd) {
			in = "/mnt" + cwd
		}
	}
	for len(args) > 0 && (args[0] == "~" || strings.HasPrefix(args[0], "-")) {
		option := args[0]
		args = args[1:]
		switch option {
		case "~":
			in = farHome
		case "--cd":
			if in = ""; len(args) > 0 && args[0] == "~" {
				in = farHome
			} else if len(args) > 0 && strings.HasPrefix(args[0], "/") {
				in = args[0]
			}
			args = args[min(1, len(args)):]
		case "-d", "--distribution", "--distribution-id", "-u", "--user", "--shell-type":
			args = args[min(1, len(args)):]
		case "--system":
		case "-e", "--exec": // no shell reads these words
			for i, word := range args {
				args[i] = "'" + strings.ReplaceAll(word, "'", `'\''`) + "'"
			}
			return strings.Join(args, " "), in, true
		case "--":
			return typedAgain(args), in, true
		default:
			return "", "", false
		}
	}
	return typedAgain(args), in, true
}

// typedAgain writes words as the line that wsl passes on, in which only a word with a space
// in it still has quotes.
func typedAgain(words []string) string {
	line := make([]string, len(words))
	for i, word := range words {
		if line[i] = word; word == "" || strings.ContainsAny(word, " \t\n") {
			line[i] = `"` + strings.NewReplacer(`\`, `\\`, `"`, `\"`).Replace(word) + `"`
		}
	}
	return strings.Join(line, " ")
}

// onDrive is a folder of a Windows drive, as WSL calls it.
var onDrive = regexp.MustCompile(`^/mnt(/[a-z](?:/.*)?)$`)

// removalInWSL looks at what is on a Windows drive, which is on this machine, and judges the
// rest by its path.
func (d *decider) removalInWSL(cwd string, operands []string, onPurpose string) keep.Verdict {
	var here, there []string
	for _, path := range operands {
		m := onDrive.FindStringSubmatch(path)
		if m == nil {
			there = append(there, path)
			continue
		}
		if path = strings.TrimSuffix(path, "/*"); host.Windows {
			path = strings.TrimPrefix(path, "/mnt")
		}
		if found, err := filepath.Glob(path); err == nil && strings.ContainsAny(path, "*?[") {
			here = append(here, found...)
		} else {
			here = append(here, path)
		}
	}
	v := farRemoval(cwd, there, onPurpose)
	if v.Reason != "" || len(here) == 0 {
		return v
	}
	local := d.removal(cwd, here, onPurpose)
	local.Cleared = append(v.Cleared, local.Cleared...)
	return local
}

// ansible reads the command its shell modules run on every machine they are given.
func (d *decider) ansible(st *syntax.Stmt, run running, sh *shell) {
	l := readLine(d.spelled(run), []string{"-m", "--module-name", "-a", "--args", "-i", "--inventory", "-u", "--user", "-l", "--limit", "-f", "--forks", "-e", "--extra-vars"})
	module := l.value("-m", "--module-name")
	switch module[strings.LastIndex(module, ".")+1:] {
	case "", "command", "shell", "raw":
		if !l.has("-C --check") {
			d.far(st, l.value("-a", "--args"), "Ansible", farHome, sh)
		}
	}
}

// far judges a script that runs on another machine or inside WSL.
func (d *decider) far(st *syntax.Stmt, script, over, cwd string, sh *shell) {
	purpose := slices.Clone(d.purpose)
	if d.homeVar != "" && d.homeVar != farHome {
		// ~ in a folder named on purpose was filled in with this machine's home.
		for _, list := range d.purpose {
			purpose = append(purpose, strings.ReplaceAll(list, d.homeVar, farHome))
		}
	}
	far := &decider{away: true, apart: over != "wsl" || d.remotely(), homeVar: farHome, device: farDevice, removal: farRemoval, purpose: purpose, sent: d.redirs(st, sh), typed: d.typed, rules: d.rules}
	where := "It would run on another machine, over " + over + "."
	if over == "wsl" {
		where, far.removal = "It would run inside WSL.", d.removalInWSL
	}
	far.script(script, &shell{cwd: cwd, depth: sh.depth + 1})
	for _, j := range far.jobs {
		j.run()
	}
	d.cleared = append(d.cleared, far.cleared...)
	if r := far.refusal.Load(); r != nil {
		first, rest, _ := strings.Cut(strings.ReplaceAll(r.Message, farHome, "~"), "\n")
		a := *r
		a.Target = strings.ReplaceAll(a.Target, farHome, "~")
		d.refuse(a, first, where, rest)
	}
}

// redirs gives the redirections that say what a command reads: its own, or on another
// machine the ones ssh was given here, when nothing there hands it something else.
func (d *decider) redirs(st *syntax.Stmt, sh *shell) []*syntax.Redirect {
	if sh.pipe != nil && sh.pipe.Y == st {
		if r := producedBy(sh.pipe.X); r != nil {
			return append([]*syntax.Redirect{r}, st.Redirs...)
		}
		return st.Redirs
	}
	if d.sent == nil || slices.ContainsFunc(st.Redirs, func(r *syntax.Redirect) bool {
		switch r.Op {
		case syntax.Hdoc, syntax.DashHdoc, syntax.WordHdoc, syntax.RdrIn, syntax.DplIn, syntax.RdrInOut:
			return true
		}
		return false
	}) {
		return st.Redirs
	}
	return d.sent
}

// producedBy gives what a command writes down a pipe as the here-document it amounts to:
// cat of one, or an echo or printf of text that is written out. Nil is anything else.
func producedBy(st *syntax.Stmt) *syntax.Redirect {
	if call, ok := st.Cmd.(*syntax.CallExpr); ok && len(call.Args) == 1 && call.Args[0].Lit() == "cat" {
		return stdinDocument(st.Redirs)
	}
	text := shellInputData{pipe: st}.text()
	if text == "" {
		return nil
	}
	return &syntax.Redirect{Op: syntax.WordHdoc, Word: &syntax.Word{Parts: []syntax.WordPart{&syntax.SglQuoted{Value: text}}}}
}

// tree refuses moving the home folder or a system folder away, and overwriting the
// owner or the modes of everything in one. No bytes are deleted, but nothing records
// what they were, and a moved home is a deleted one when it lands in a folder that a
// restart clears. Giving a home on another machine to its user is a step in setting
// one up, and is left alone.
func (d *decider) tree(run running) {
	var operands []word
	recursive, into, by := false, false, false
	for i := 0; i < len(run.args); i++ {
		a := run.args[i]
		if !a.known || a.all || len(a.text) < 2 || a.text[0] != '-' {
			operands = append(operands, a)
			continue
		}
		if a.text == "--" {
			operands = append(operands, run.args[i+1:]...)
			break
		}
		name, _, attached := strings.Cut(a.text, "=")
		short := name[1] != '-'
		recursive = recursive || name == "--recursive" || short && strings.Contains(name, "R")
		by = by || name == "--reference"
		if run.name == "mv" {
			into = into || name == "--target-directory" || short && strings.Contains(name, "t")
			if !attached && (name == "--target-directory" || name == "--suffix" || short && strings.HasSuffix(name, "t") || name == "-S") {
				i++
			}
		} else if name == "--reference" && !attached {
			i++
		}
	}
	does := "would move away, with every program, login and setting that is looked for there"
	switch {
	case run.name == "mv":
		if !into && len(operands) > 0 {
			operands = operands[:len(operands)-1]
		}
	case !recursive:
		return
	default:
		does = "would have the owner or the modes of every file in it overwritten, and nothing records what they were"
		if run.name != "chmod" && !by && len(operands) > 0 {
			operands = operands[1:]
		}
	}
	for _, o := range operands {
		path, ok := "", false
		if o.known {
			path, ok = spot(run.cwd, o.text)
		}
		if !ok {
			continue
		}
		path = filepath.Clean(path)
		real := path
		if !d.away {
			if resolved, err := filepath.EvalSymlinks(path); err == nil {
				real = resolved
			}
		}
		setUp := d.away && (run.name == "chown" || run.name == "chgrp")
		isHome := path == "/root" || (d.away && !systemFolders[path] && wholeSystem(path)) || (d.where.Home != "" && real == d.where.Home)
		if isHome && !setUp || systemFolders[path] && !isHome {
			d.refuse(answer{Rule: keep.System, Target: path, Fixed: true}, unwritten, path+" "+does+".",
				"If a variable was empty or a path came out wrong, print the path and name the folder you meant.", askFirst)
			return
		}
	}
}

// The tools that delete a disk volume, a storage pool or a virtual machine, and the
// verb each one takes.
var storageTools = map[string]string{"lvremove": "", "vgremove": "", "pvremove": "", "zpool": "destroy", "zfs": "destroy",
	"qm": "destroy", "pct": "destroy"}

func hasStorage(name string) bool {
	_, ok := storageTools[name]
	return ok
}

// storage refuses deleting a volume, a pool or a virtual machine that the command does
// not also name in HOV_GUARD_REMOVE. A ZFS snapshot is left alone: pruning those is
// routine, and what they were taken of stays. So is a name that is not written out in a
// command that speaks of snapshots.
func (d *decider) storage(run running) {
	args := d.spelled(run)
	verb := storageTools[run.name]
	if verb != "" {
		if len(args) == 0 || args[0] != verb {
			return
		}
		args = args[1:]
	}
	var names []string
	for len(args) > 0 {
		if text, rest, ok := valueOption(args, "--select", "-S"); ok && verb == "" {
			names, args = append(names, text), rest
			continue
		}
		if _, rest, ok := valueOption(args, "--config", "--commandprofile", "--devices", "--devicesfile", "--autobackup", "-A", "--driver"); ok && verb == "" {
			args = rest
			continue
		}
		arg := args[0]
		args = args[1:]
		dry := verb == "" && (arg == "-t" || arg == "--test") || run.name == "zfs" && len(arg) > 1 && arg[0] == '-' && strings.Contains(arg, "n")
		if dry || arg == "--help" || arg == "-h" {
			return
		}
		if !strings.HasPrefix(arg, "-") && !(run.name == "zfs" && strings.ContainsAny(arg, "@#")) {
			names = append(names, arg)
		}
		if verb != "" && run.name != "zfs" && run.name != "zpool" {
			break // the machine's number; what follows are its options
		}
	}
	if len(names) == 0 && !run.piped || d.onlyAsked(run, names) {
		return
	}
	if run.name == "zfs" && strings.Contains(strings.ToLower(d.typed), "snap") &&
		!slices.ContainsFunc(names, func(name string) bool { return !strings.ContainsRune(name, elsewhere) }) {
		return
	}
	d.refuse(answer{Rule: ruleVolume}, refused,
		"`"+strings.TrimSpace(run.name+" "+verb)+"` deletes a whole volume, pool or virtual machine with everything on it, and nothing brings it back.",
		keep.Meant("name it: %s=<name> %s <name>. Several are separated by ':'.", keep.Named, strings.TrimSpace(run.name+" "+verb)))
}

// listed judges `find ... | xargs rm`: without -r the stand-in lets each file go, and a
// find that picks nothing lists all of them.
func (d *decider) listed(st *syntax.Stmt, run running, sh *shell) {
	if !run.piped || sh.pipe == nil || sh.pipe.Y != st {
		return
	}
	recursive, named := removes(run.args)
	c, ok := sh.pipe.X.Cmd.(*syntax.CallExpr)
	if !ok || recursive && !d.away || slices.ContainsFunc(named, func(w word) bool { return w.known && w.text != "{}" }) {
		return
	}
	args := d.filledAll(c.Args, sh)
	words := make([]word, len(args))
	for i, w := range args {
		words[i] = d.read(w)
	}
	from := running{cwd: sh.cwd, skip: run.skip, away: d.away}
	if !unwrap(words, args, &from) || from.name != "find" ||
		hasWord(from.args, "-exec", "-execdir", "-ok", "-okdir", "-printf", "-delete") {
		return
	}
	from.args = append(slices.Clone(from.args), word{text: "-delete", known: true})
	from.raw = append(slices.Clone(from.raw), &syntax.Word{})
	d.find(from, sh)
}
