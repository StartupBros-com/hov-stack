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
		run.args[i].disk = !a.known && i < len(run.raw) && d.namesDisk(run.raw[i])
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
			if out, isOut := strings.CutPrefix(a.text, "of="); isOut || a.disk {
				a.text = out
				written = append(written, a)
			}
		}
	case run.name == "cp":
		written = copiedTo(run.args)
	}
	// lsblk -dnpo NAME | xargs wipefs -a
	if run.piped && sh.pipe != nil && sh.pipe.Y == st && d.listsDisks(sh.pipe.X) {
		written = slices.Clone(written)
		for i, a := range written {
			written[i].disk = a.disk || strings.Contains(a.text, "{}")
		}
		if run.name != "dd" && run.name != "cp" && run.name != "ddrescue" {
			written = append(written, word{disk: true})
		}
	}
	d.overwrites(run.cwd, run.name, written)
}

// overwrites refuses when one of the files that by writes to is a disk.
func (d *decider) overwrites(cwd, by string, written []word) {
	for _, a := range written {
		if a.disk {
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
			to.disk = !to.known && d.namesDisk(r.Word)
			d.overwrites(cwd, "this redirect", []word{to})
		}
	}
}

// listers are the programs that print the names of disks.
var listers = set("findmnt lsblk df blkid mount swapon pvs diskutil rootdev grub-probe bootctl")

var (
	// diskName is the name of a disk, or the start of one, or a file or folder that lists them.
	diskName = regexp.MustCompile(`^/(?:dev/(?:(?:[svh]d|xvd|nvme|mmcblk|md|dm-|r?disk)[^/]*|(?:mapper|disk|zvol)/.*)?|dev|proc/(?:self/)?mounts|proc/(?:partitions|swaps)|etc/(?:fstab|mtab)|sys/(?:class/)?block(?:/.*)?)$`)
	// aPartition is what can follow the name of a disk.
	aPartition = regexp.MustCompile(`^p?\d*$`)
)

// namesDisk reports a word that stands for a disk, but for one that only shows when the
// command runs: a variable that holds it, what a lister prints, /dev/$name or /dev/sd*.
// With more of a name behind it, it is a file: "$disk.txt", "$(findmnt -no TARGET /x)/log".
func (d *decider) namesDisk(w *syntax.Word) bool {
	var parts []syntax.WordPart
	for _, part := range w.Parts {
		if q, ok := part.(*syntax.DblQuoted); ok {
			parts = append(parts, q.Parts...)
		} else {
			parts = append(parts, part)
		}
	}
	if len(parts) > 0 {
		if lit, ok := parts[0].(*syntax.Lit); ok && strings.HasPrefix(lit.Value, "of=") {
			held := *lit
			if held.Value = lit.Value[len("of="):]; held.Value != "" {
				parts = append([]syntax.WordPart{&held}, parts[1:]...)
			} else {
				parts = parts[1:]
			}
		}
	}
	if len(parts) == 0 {
		return false
	}
	switch first := parts[0].(type) {
	case *syntax.Lit:
		return diskName.MatchString(first.Value)
	case *syntax.SglQuoted:
		return diskName.MatchString(first.Value)
	case *syntax.ParamExp:
		if first.Param == nil || !d.disks[first.Param.Value] && (first.Exp == nil || first.Exp.Word == nil || !d.namesDisk(first.Exp.Word)) {
			return false
		}
	case *syntax.CmdSubst:
		if !d.listsDisks(first) {
			return false
		}
	default:
		return false
	}
	return !slices.ContainsFunc(parts[1:], func(part syntax.WordPart) bool {
		lit, ok := part.(*syntax.Lit)
		return ok && !aPartition.MatchString(lit.Value)
	})
}

// listsDisks reports a part of a script in which a lister runs, or a command that is given
// the name of a disk.
func (d *decider) listsDisks(part syntax.Node) (found bool) {
	syntax.Walk(part, func(node syntax.Node) bool {
		call, ok := node.(*syntax.CallExpr)
		if !ok || found {
			return !found
		}
		program := true
		for _, w := range call.Args {
			text, _ := literal(unslashed(w.Parts), false)
			name := text[strings.LastIndexByte(text, '/')+1:]
			found = found || program && listers[name] || diskName.MatchString(text)
			if param, ok := leadingParam(w); ok {
				found = found || d.disks[param]
			}
			program = program && (setters[name] || name == "command" || strings.HasPrefix(text, "-"))
		}
		return !found
	})
	return found
}

// leadingParam gives the variable a word starts with.
func leadingParam(w *syntax.Word) (string, bool) {
	parts := w.Parts
	if len(parts) > 0 {
		if q, ok := parts[0].(*syntax.DblQuoted); ok {
			parts = q.Parts
		}
	}
	if len(parts) == 0 {
		return "", false
	}
	p, ok := parts[0].(*syntax.ParamExp)
	if !ok || p.Param == nil {
		return "", false
	}
	return p.Param.Value, true
}

// holdDisks notes, before a script is judged, the variables it gives the name of a disk.
func (d *decider) holdDisks(file *syntax.File) {
	if d.disks == nil {
		d.disks = map[string]bool{}
	}
	// reads notes what read and mapfile fill in a part of the script that is fed such names.
	reads := func(part syntax.Node) {
		syntax.Walk(part, func(node syntax.Node) bool {
			if call, ok := node.(*syntax.CallExpr); ok && len(call.Args) > 0 {
				if name, _ := literal(unslashed(call.Args[0].Parts), false); name == "read" || name == "mapfile" || name == "readarray" {
					for _, w := range call.Args[1:] {
						if text, ok := literal(w.Parts, false); ok && syntax.ValidName(text) {
							d.disks[text] = true
						}
					}
				}
			}
			return true
		})
	}
	syntax.Walk(file, func(node syntax.Node) bool {
		switch x := node.(type) {
		case *syntax.Assign:
			if x.Name == nil {
				break
			}
			if x.Value != nil && d.namesDisk(x.Value) || x.Array != nil && slices.ContainsFunc(x.Array.Elems, func(e *syntax.ArrayElem) bool { return e.Value != nil && d.namesDisk(e.Value) }) {
				d.disks[x.Name.Value] = true
			}
		case *syntax.WordIter:
			if x.Name != nil && slices.ContainsFunc(x.Items, d.namesDisk) {
				d.disks[x.Name.Value] = true
			}
		case *syntax.BinaryCmd:
			if (x.Op == syntax.Pipe || x.Op == syntax.PipeAll) && d.listsDisks(x.X) {
				reads(x.Y)
			}
		case *syntax.Stmt:
			if x.Cmd != nil && slices.ContainsFunc(x.Redirs, func(r *syntax.Redirect) bool {
				text := ""
				if r.Word != nil {
					text, _ = literal(r.Word.Parts, false)
				}
				return r.Word != nil && (r.Op == syntax.RdrIn && diskName.MatchString(text) || r.Op != syntax.Hdoc && r.Op != syntax.DashHdoc && d.listsDisks(r.Word))
			}) {
				reads(x.Cmd)
			}
		}
		return true
	})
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
