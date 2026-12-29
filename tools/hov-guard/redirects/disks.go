package main

import (
	"fmt"
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// Programs that write over every device they are given.
var diskTools = map[string]bool{"mkfs": true, "mke2fs": true, "mkswap": true, "blkdiscard": true, "shred": true, "tee": true,
	"nwipe": true, "scrub": true, "wipe": true, "mkdosfs": true, "mkntfs": true, "mkexfatfs": true}

// Programs that write to a device only when told to.
var diskEditors = map[string]func(args []word) bool{
	"wipefs": wipes, "sgdisk": clearsTable,
	"sfdisk":     writesTable("dJlFTVgsnvhA", "OouXYwWN"),
	"fdisk":      writesTable("lxsvVh", "bcLotuCHSwW"),
	"gdisk":      writesTable("l", ""),
	"parted":     func(args []word) bool { return says(args, "mklabel", "mktable", "rm", "resizepart") },
	"cryptsetup": func(args []word) bool { return says(args, "luksFormat", "format", "luksErase", "erase") },
	"nvme":       func(args []word) bool { return says(args, "format", "sanitize", "write-zeroes", "delete-ns") },
	"mdadm":      starts("--create", "-C", "--zero-superblock"),
	"sg_format":  starts("--format", "-F"),
	"hdparm":     starts("--security-erase", "--security-erase-enhanced", "--trim-sector-ranges"),
	"badblocks":  overwritesBlocks,
}

// disk refuses a command that would write over a disk or a partition that is on this
// machine now. An image file, and a device that is not there, are left alone.
func (d *decider) disk(st *syntax.Stmt, run running, sh *shell) {
	run.args = slices.Clone(run.args)
	for i, a := range run.args {
		if !a.known && i < len(run.raw) {
			run.args[i].disk = d.holds(run.raw[i])
		}
	}
	written := run.args
	switch editor := diskEditors[run.name]; {
	case editor != nil:
		if !editor(run.args) {
			return
		}
		written = d.disksOf(run.args)
	case run.name == "ddrescue":
		written = rescuedTo(run.args)
	case run.name == "dd":
		written = nil
		for _, a := range run.args {
			if out, isOut := strings.CutPrefix(a.text, "of="); isOut || a.disk > otherwise {
				a.text = out
				written = append(written, a)
			}
		}
	case run.name == "cp":
		written = copiedTo(run.args)
	}
	// lsblk -dnpo NAME | xargs wipefs -a
	if run.piped && sh.pipe != nil && sh.pipe.Y == st {
		what, _ := d.prints(sh.pipe.X)
		placed := slices.ContainsFunc(run.args, func(a word) bool { return handed.MatchString(strings.TrimPrefix(a.text, "of=")) })
		written = slices.Clone(written)
		for i, a := range written {
			if handed.MatchString(a.text) {
				written[i].disk = what
			}
		}
		if !placed && run.name != "dd" && run.name != "cp" && run.name != "ddrescue" {
			written = append(written, word{disk: what})
		}
	}
	d.overwrites(run.cwd, run.name, written)
}

// overwrites refuses when one of the files that by writes to is a disk.
func (d *decider) overwrites(cwd, by string, written []word) {
	for _, a := range written {
		// What a table of mounts names is also a folder to copy into, and /dev/$name a
		// terminal to write to: only the tools made for disks are refused on a guess.
		if a.disk == namedDisk || a.disk == mayBeDisk && by != "cp" && by != "tee" && by != "this redirect" {
			d.refuse(answer{Rule: ruleDisk}, unwritten,
				by+" would write over a disk that the command itself only picks while it runs, so nothing can say beforehand which one that is.",
				"Look the name up on its own first, with findmnt or lsblk. Then write it out in the command, as in /dev/sdb: hov-guard checks whether that disk is in use.")
			continue
		}
		if !a.known || a.all || a.text == "" {
			continue
		}
		path := a.text
		if path[0] != '/' {
			if cwd == "" {
				continue
			}
			// A parent component after a link belongs to the link's target.
			// Let blockDevice resolve it before cleaning the path.
			path = cwd + "/" + path
		}
		block, busy := d.device(path)
		if !block {
			continue
		}
		where := "on this machine"
		if d.away {
			where = "on that machine"
		}
		lines := []string{unwritten, fmt.Sprintf("%s is a disk or a partition %s, and %s would write over what is on it.", path, where, by)}
		refusal := answer{Rule: ruleDisk, Target: path}
		switch {
		case busy != "":
			refusal.Fixed = true
			lines = append(lines, busy, askFirst)
		case d.onPurpose(path):
			d.cleared = append(d.cleared, keep.Verdict{Reason: ruleDisk, Path: path})
			continue
		default:
			lines = append(lines, keep.Meant("set %s=%s on the command you ran.", keep.Named, path))
		}
		d.refuse(refusal, lines...)
	}
}

// redirected looks for a disk among the files a statement's redirects write to.
func (d *decider) redirected(redirs []*syntax.Redirect, cwd string) {
	for _, r := range redirs {
		if out, ok := fileOutput(r); ok && (out.Mode == "truncate" || out.Mode == "clobber" || out.Mode == "append") {
			to := d.read(r.Word)
			if !to.known {
				to.disk = d.holds(r.Word)
			}
			d.overwrites(cwd, "this redirect", []word{to})
		}
	}
}

// diskHeld says what a word or a variable stands for, as far as writing over a disk goes.
type diskHeld int

const (
	otherwise diskHeld = iota // a file, a folder, a size, or nobody can say
	spareDisk                 // a loop device and its like, made to be written to
	mayBeDisk                 // out of a table that names other things too, or /dev/$name for any device
	namedDisk
)

// listers are the programs that print the names of disks.
var listers = set("findmnt lsblk df blkid mount swapon pvs diskutil rootdev grub-probe bootctl")

// passers print what they are given, or a part of it.
var passers = set("readlink realpath ls find echo printf basename cat awk gawk mawk sed grep head tail cut sort tr")

var (
	diskName  = regexp.MustCompile(`^/dev/(?:(?:[svh]d|xvd|nvme|mmcblk|md|dm-|r?disk|root$)[^/]*|(?:mapper|disk|zvol)/.*|[*?\[{].*)$`)
	diskStart = regexp.MustCompile(`^(?:[svh]d|xvd|nvme|mmcblk)`) // find /dev -name 'sd*'
	diskTable = regexp.MustCompile(`^/(?:proc/(?:self/)?mounts|proc/(?:partitions|swaps)|etc/(?:fstab|mtab)|sys/(?:class/)?block(?:/.*)?)$`)
	spareName = regexp.MustCompile(`^(?:/dev/)?(?:loop|nbd|z?ram)\d*`)
	// aColumn is one with the name of a disk, in what a lister is asked to print.
	aColumn = regexp.MustCompile(`(?i)^(?:source|k?name|path|pv_name|device|disk)$`)
	// aPartition is what can follow the name of a disk, and handed is where xargs puts it.
	aPartition = regexp.MustCompile(`^p?\d*$`)
	handed     = regexp.MustCompile(`^(?:/dev/)?(?:\{\}|[%@])p?\d*$`)
)

// flat gives the parts of a word without its quotes, neighbouring text in one piece.
func flat(w *syntax.Word) (parts []syntax.WordPart) {
	var text strings.Builder
	end := func() {
		if text.Len() > 0 {
			parts = append(parts, &syntax.Lit{Value: text.String()})
			text.Reset()
		}
	}
	add := func(part syntax.WordPart) {
		switch p := part.(type) {
		case *syntax.Lit:
			text.WriteString(p.Value)
		case *syntax.SglQuoted:
			text.WriteString(p.Value)
		default:
			end()
			parts = append(parts, part)
		}
	}
	for _, part := range w.Parts {
		if q, ok := part.(*syntax.DblQuoted); ok {
			for _, inner := range q.Parts {
				add(inner)
			}
		} else {
			add(part)
		}
	}
	end()
	return parts
}

// holds says what a word stands for when it is not written out, or not only: /dev/$name,
// /dev/sd*, a variable, or what a lister prints. With more of a name behind it, it is a
// file: "$disk.txt", "$(findmnt -no TARGET /x)/log".
func (d *decider) holds(w *syntax.Word) diskHeld {
	parts := flat(w)
	if len(parts) > 0 {
		if lit, ok := parts[0].(*syntax.Lit); ok {
			if lit.Value = strings.TrimPrefix(lit.Value, "of="); lit.Value == "" {
				parts = parts[1:]
			}
		}
	}
	if len(parts) == 0 {
		return otherwise
	}
	what := otherwise
	switch first := parts[0].(type) {
	case *syntax.Lit:
		switch {
		case spareName.MatchString(first.Value):
			return spareDisk
		case diskName.MatchString(first.Value):
			return namedDisk
		case first.Value == "/dev/" && len(parts) > 1:
			if from, ok := parts[1].(*syntax.ParamExp); ok && from.Param != nil && d.disks[from.Param.Value] != otherwise {
				return d.disks[from.Param.Value]
			} else if ok {
				return mayBeDisk
			}
			return namedDisk
		}
	case *syntax.ParamExp:
		if first.Param != nil {
			what = d.disks[first.Param.Value]
		}
		if first.Exp != nil && first.Exp.Word != nil && what == otherwise {
			what = d.holds(first.Exp.Word) // ${DISK:-/dev/sdb}
		}
	case *syntax.CmdSubst:
		what, _ = d.prints(first)
	}
	if slices.ContainsFunc(parts[1:], func(part syntax.WordPart) bool {
		lit, ok := part.(*syntax.Lit)
		return ok && !aPartition.MatchString(lit.Value)
	}) {
		return otherwise
	}
	return what
}

// listsDisks says whether a lister prints the names of disks, and in which column.
func listsDisks(run running) (what diskHeld, column int) {
	var printed string // the value of -o, or of --show and --target
	for i, a := range run.args {
		option, value, joined := strings.Cut(a.text, "=")
		switch {
		case option == "--output" || option == "--show" && joined || option == "--target" && run.name == "grub-probe":
		case strings.HasPrefix(option, "--") || !strings.HasPrefix(option, "-"):
			continue
		default:
			letters, rest, isOutput := strings.Cut(a.text, "o")
			if run.name == "grub-probe" {
				letters, rest, isOutput = strings.Cut(a.text, "t")
			}
			if !isOutput || strings.ContainsAny(letters, "sLUtTSMN") { // the letters of a value
				continue
			}
			value, joined = strings.TrimPrefix(rest, "="), rest != ""
		}
		if !joined && i+1 < len(run.args) {
			value = run.args[i+1].text
		}
		printed = value
	}
	says := func(options ...string) bool {
		return slices.ContainsFunc(run.args, func(a word) bool { return slices.Contains(options, a.text) })
	}
	switch {
	case run.name == "bootctl" && !says("-R", "--print-root-device"), run.name == "blkid" && printed == "value":
		return otherwise, 0
	case run.name == "bootctl" || run.name == "rootdev" || run.name == "blkid" && (printed == "device" || says("-L", "-U", "--label", "--uuid")):
		return namedDisk, 0
	case printed != "" && run.name != "blkid":
		at := slices.IndexFunc(strings.Split(printed, ","), aColumn.MatchString)
		if at < 0 {
			return otherwise, 0
		}
		return namedDisk, at
	case run.name == "findmnt":
		return mayBeDisk, 1
	}
	return mayBeDisk, 0
}

// prints says what a part of a script prints, by the listers in it and by what its other
// programs are given, and in which column a disk stands.
func (d *decider) prints(part syntax.Node) (what diskHeld, column int) {
	spare := false
	syntax.Walk(part, func(node syntax.Node) bool {
		switch x := node.(type) {
		case *syntax.Redirect:
			if x.Op == syntax.RdrIn && x.Word != nil {
				if text, _ := literal(x.Word.Parts, false); diskTable.MatchString(text) {
					what = max(what, mayBeDisk)
				}
			}
		case *syntax.CallExpr:
			words := make([]word, len(x.Args))
			for i, w := range x.Args {
				words[i].text, words[i].known = literal(unslashed(w.Parts), false)
			}
			var run running
			if !unwrap(words, x.Args, &run) {
				break
			}
			spare = spare || run.name == "losetup"
			if listers[run.name] {
				if printed, at := listsDisks(run); printed > what {
					what, column = printed, at
				}
			} else if !passers[run.name] {
				break
			}
			but := strings.HasSuffix(run.name, "grep") && slices.ContainsFunc(run.args, leavesOut)
			inDev := run.name == "find" && slices.ContainsFunc(run.args, func(a word) bool { return a.text == "/dev" || a.text == "/dev/" })
			for _, w := range run.raw {
				given := otherwise
				if parts := flat(w); len(parts) > 0 {
					switch first := parts[0].(type) {
					case *syntax.Lit:
						switch {
						case diskTable.MatchString(first.Value):
							given = mayBeDisk
						case but: // what grep -v is given is what it leaves out
						case strings.HasPrefix(first.Value, "/") && spareName.MatchString(first.Value):
							given = spareDisk
						case diskName.MatchString(first.Value) || first.Value == "/dev/" && len(parts) > 1 || inDev && diskStart.MatchString(first.Value):
							given = namedDisk
						}
					case *syntax.ParamExp:
						if first.Param != nil && !but {
							given = d.disks[first.Param.Value]
						}
					}
				}
				spare = spare || given == spareDisk
				if passers[run.name] {
					what = max(what, given)
				}
			}
		}
		return true
	})
	if spare {
		return spareDisk, 0
	}
	return what, column
}

// leavesOut reports grep -v.
func leavesOut(a word) bool {
	return a.text == "--invert-match" || len(a.text) > 1 && a.text[0] == '-' && a.text[1] != '-' && strings.Contains(a.text, "v")
}

// noteDisks notes, before a script is judged, which variables hold the name of a disk. One
// that the script also gives something else is left out.
func (d *decider) noteDisks(file *syntax.File) {
	if d.disks == nil {
		d.disks = map[string]diskHeld{}
	}
	note := func(name string, what diskHeld) {
		if was, seen := d.disks[name]; seen {
			what = min(was, what)
		}
		d.disks[name] = what
	}
	most := func(words []*syntax.Word) (what diskHeld) {
		for _, w := range words {
			what = max(what, d.holds(w))
		}
		return what
	}
	type input struct {
		what   diskHeld
		column int
	}
	fed := map[*syntax.CallExpr]input{} // what read and mapfile are fed
	feed := func(part syntax.Node, from func() (diskHeld, int)) {
		var in input
		asked := false
		syntax.Walk(part, func(node syntax.Node) bool {
			if call, ok := node.(*syntax.CallExpr); ok && len(filledBy(call)) > 0 {
				if !asked {
					in.what, in.column = from()
					asked = true
				}
				if in.what > fed[call].what {
					fed[call] = in
				}
			}
			return true
		})
	}
	syntax.Walk(file, func(node syntax.Node) bool {
		switch x := node.(type) {
		case *syntax.Assign:
			switch {
			case x.Name == nil:
			case x.Array != nil:
				var words []*syntax.Word
				for _, e := range x.Array.Elems {
					if e.Value != nil {
						words = append(words, e.Value)
					}
				}
				note(x.Name.Value, most(words))
			case x.Value != nil:
				if text, ok := literal(x.Value.Parts, false); ok && !strings.ContainsAny(text, "/.") {
					break // D= or D=none, until it gets its value
				}
				note(x.Name.Value, d.holds(x.Value))
			}
		case *syntax.WordIter:
			if x.Name != nil {
				note(x.Name.Value, most(x.Items))
			}
		case *syntax.BinaryCmd:
			if x.Op == syntax.Pipe || x.Op == syntax.PipeAll {
				feed(x.Y, func() (diskHeld, int) { return d.prints(x.X) })
			}
		case *syntax.Stmt:
			for _, r := range x.Redirs {
				if x.Cmd == nil || r.Word == nil || r.Op != syntax.RdrIn && r.Op != syntax.WordHdoc {
					continue
				}
				feed(x.Cmd, func() (diskHeld, int) {
					if text, _ := literal(r.Word.Parts, false); r.Op == syntax.RdrIn && diskTable.MatchString(text) {
						return mayBeDisk, 0
					}
					if r.Op == syntax.RdrIn {
						return d.prints(r.Word) // < <(lsblk -no PATH)
					}
					if parts := flat(r.Word); len(parts) == 1 {
						if from, ok := parts[0].(*syntax.CmdSubst); ok {
							return d.prints(from)
						}
					}
					return d.holds(r.Word), 0
				})
			}
		case *syntax.CallExpr:
			names := filledBy(x)
			for i, name := range names {
				if i == min(fed[x].column, len(names)-1) { // the last one takes the rest of the line
					note(name, fed[x].what)
				} else {
					note(name, otherwise)
				}
			}
		}
		return true
	})
}

// filledBy gives the variables that read, mapfile or readarray fill.
func filledBy(call *syntax.CallExpr) (names []string) {
	if len(call.Args) == 0 {
		return nil
	}
	program, _ := literal(unslashed(call.Args[0].Parts), false)
	valued, unnamed := "dinNptu", "REPLY"
	switch program {
	case "read":
	case "mapfile", "readarray":
		valued, unnamed = "dnOsuCc", "MAPFILE"
	default:
		return nil
	}
	for i := 1; i < len(call.Args); i++ {
		text, _ := literal(call.Args[i].Parts, false)
		if len(text) > 1 && text[0] == '-' {
			if strings.Contains(valued, text[len(text)-1:]) {
				i++ // its value
			}
		} else if syntax.ValidName(text) {
			names = append(names, text)
		}
	}
	if len(names) == 0 {
		return []string{unnamed}
	}
	return names
}

// copiedTo gives the file cp writes: its last operand, unless an option names a folder
// to copy into.
func copiedTo(args []word) []word {
	var operands []word
	for i := 0; i < len(args); i++ {
		a := args[i]
		if a.known && a.text == "--" {
			operands = append(operands, args[i+1:]...)
			break
		}
		if !a.known || len(a.text) < 2 || a.text[0] != '-' {
			operands = append(operands, a)
			continue
		}
		if strings.HasPrefix(a.text, "--") {
			if strings.HasPrefix(a.text, "--t") {
				return nil
			}
			if slices.Contains([]string{"--suffix", "--sparse", "--no-preserve"}, a.text) {
				i++ // its value
			}
			continue
		}
		letters, suffix, suffixed := strings.Cut(a.text, "S")
		if strings.Contains(letters, "t") {
			return nil
		}
		if suffixed && suffix == "" {
			i++
		}
	}
	if len(operands) < 2 {
		return nil
	}
	return operands[len(operands)-1:]
}

// says reports one of these verbs among the words, also inside a quoted word that
// holds a whole instruction (parted -s /dev/x 'mklabel gpt').
func says(args []word, verbs ...string) bool {
	return slices.ContainsFunc(args, func(a word) bool {
		return a.known && slices.ContainsFunc(strings.Fields(a.text), func(text string) bool { return slices.Contains(verbs, text) })
	})
}

// clearsTable reports that sgdisk is told to drop partitions or a whole table. Its
// other changes add a partition or rename one.
func clearsTable(args []word) bool {
	clears := false
	for _, a := range args {
		if !a.known || len(a.text) < 2 || a.text[0] != '-' {
			continue
		}
		if name, _, _ := strings.Cut(a.text, "="); strings.HasPrefix(name, "--") {
			if name == "--pretend" {
				return false
			}
			clears = clears || slices.Contains([]string{"--zap-all", "--zap", "--clear", "--delete", "--load-backup", "--replicate"}, name)
			continue
		}
		// The letters of a cluster end at the first one that takes a value.
		for _, letter := range a.text[1:] {
			if letter == 'P' {
				return false
			}
			clears = clears || strings.ContainsRune("ZzodlR", letter)
			if strings.ContainsRune("aAbcdehijklmnNrRStTuU", letter) {
				break
			}
		}
	}
	return clears
}

// writesTable gives the check that sfdisk, fdisk or gdisk was not told to only read, from
// its letters that only read and its letters that take a value. They take what to write
// from standard input.
func writesTable(reads, valued string) func(args []word) bool {
	return func(args []word) bool {
		for _, a := range args {
			if !a.known || len(a.text) < 2 || a.text[0] != '-' {
				continue
			}
			if name, _, _ := strings.Cut(a.text, "="); strings.HasPrefix(name, "--") {
				if strings.HasPrefix(name, "--part-") || slices.Contains([]string{"--dump", "--json", "--list", "--list-details", "--list-free",
					"--list-types", "--no-act", "--show-size", "--getsz", "--show-geometry", "--verify", "--version", "--help",
					"--disk-id", "--activate"}, name) {
					return false
				}
				continue
			}
			// The letters of a cluster end at the first one that takes a value.
			letters := a.text
			if k := strings.IndexAny(letters, valued); k >= 0 {
				letters = letters[:k]
			}
			if strings.ContainsAny(letters, reads) {
				return false
			}
		}
		return true
	}
}

// wipes reports that wipefs is told to erase, and not only to say what it would erase.
func wipes(args []word) bool {
	erases, tries := false, false
	// A long option counts written in full or cut short, as far as it is still
	// the only one that fits.
	short := func(written, option string, least int) bool {
		return len(written) >= least && strings.HasPrefix(option, written)
	}
	for _, a := range args {
		if a.known && a.text == "--" {
			break // what follows names devices, whatever it looks like
		}
		if !a.known || len(a.text) < 2 || a.text[0] != '-' {
			continue
		}
		if long, isLong := strings.CutPrefix(a.text, "--"); isLong {
			long, _, _ = strings.Cut(long, "=")
			erases = erases || short(long, "all", 1) || short(long, "offset", 2)
			tries = tries || short(long, "no-act", 3)
			continue
		}
		if strings.ContainsAny(a.text, "ao") {
			erases = true
		}
		// The letters of a cluster end at the first one that takes a value (-o, -O,
		// -t): what follows it in the word is that value.
		letters := a.text[1:]
		if k := strings.IndexAny(letters, "oOt"); k >= 0 {
			letters = letters[:k]
		}
		if strings.Contains(letters, "n") {
			tries = true
		}
	}
	return erases && !tries
}
