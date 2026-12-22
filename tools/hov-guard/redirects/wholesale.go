package main

import (
	"path/filepath"
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// Losses that reach the home folder, a disk or a pool by another road than rm: moved
// away, its modes overwritten, deleted from inside Python or Node, or deleted on
// another machine over ssh.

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
	return systemFolders[path] || parent == "/home" || parent == "/Users"
}

// farRemoval judges a removal on another machine by its path alone.
func farRemoval(_ string, operands []string, _ string) keep.Verdict {
	for _, path := range operands {
		if path = filepath.Clean(path); wholeSystem(path) {
			return keep.Verdict{Reason: keep.System, Path: path, Fixed: true}
		}
	}
	return keep.Verdict{}
}

var farDisk = regexp.MustCompile(`^/dev/(?:(?:sd|vd|xvd|hd)[a-z]+\d*|nvme\d+n\d+(?:p\d+)?|mmcblk\d+(?:p\d+)?|md\d+|dm-\d+|(?:mapper|disk|zvol)/.+)$`)

func farDevice(path string) (block bool, busy string) {
	return farDisk.MatchString(filepath.Clean(path)), ""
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

// ssh reads the script a command runs on another machine, with the same rules and
// without looking at a disk: a folder there is judged by its path, and one that is not
// written out is left alone.
func (d *decider) ssh(st *syntax.Stmt, run running, sh *shell) {
	script, ok := remoteScript(d.spelled(run))
	if !ok || run.piped {
		return
	}
	if strings.TrimSpace(script) == "" {
		script = "sh" // the login shell, which reads what ssh is handed
	}
	far := &decider{away: true, homeVar: farHome, device: farDevice, removal: farRemoval, purpose: d.purpose, sent: d.redirs(st, sh), typed: d.typed}
	far.script(script, &shell{cwd: farHome, depth: sh.depth + 1})
	for _, j := range far.jobs {
		j.run()
	}
	d.cleared = append(d.cleared, far.cleared...)
	if r := far.refusal.Load(); r != nil {
		first, rest, _ := strings.Cut(strings.ReplaceAll(r.Message, farHome, "~"), "\n")
		a := *r
		a.Target = strings.ReplaceAll(a.Target, farHome, "~")
		d.refuse(a, first, "It would run on another machine, over ssh.", rest)
	}
}

// redirs gives the redirections that say what a command reads: its own, or on another
// machine the ones ssh was given here, when nothing there hands it something else.
func (d *decider) redirs(st *syntax.Stmt, sh *shell) []*syntax.Redirect {
	if d.sent == nil || (sh.pipe != nil && sh.pipe.Y == st) || slices.ContainsFunc(st.Redirs, func(r *syntax.Redirect) bool {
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
		"To delete one on purpose, name it: "+keep.Named+"=<name> "+strings.TrimSpace(run.name+" "+verb)+" <name>. Several are separated by ':'.")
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
	words := make([]word, len(c.Args))
	for i, w := range c.Args {
		words[i] = d.read(w)
	}
	from := running{cwd: sh.cwd, skip: run.skip, away: d.away}
	if !unwrap(words, c.Args, &from) || from.name != "find" ||
		hasWord(from.args, "-exec", "-execdir", "-ok", "-okdir", "-printf", "-delete") {
		return
	}
	from.args = append(slices.Clone(from.args), word{text: "-delete", known: true})
	from.raw = append(slices.Clone(from.raw), &syntax.Word{})
	d.find(from, sh)
}
