package main

import (
	"fmt"
	"slices"
	"strings"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
	"mvdan.cc/sh/v3/syntax"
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
func (d *decider) disk(run running) {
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
			if out, isOut := strings.CutPrefix(a.text, "of="); isOut {
				a.text = out
				written = append(written, a)
			}
		}
	case run.name == "cp":
		written = copiedTo(run.args)
	}
	d.overwrites(run.cwd, run.name, written)
}

// overwrites refuses when one of the files that by writes to is a disk.
func (d *decider) overwrites(cwd, by string, written []word) {
	for _, a := range written {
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
			lines = append(lines, fmt.Sprintf("To do it on purpose, set %s=%s on the command you ran.", keep.Named, path))
		}
		d.refuse(refusal, lines...)
	}
}

// redirected looks for a disk among the files a statement's redirects write to.
func (d *decider) redirected(redirs []*syntax.Redirect, cwd string) {
	for _, r := range redirs {
		if out, ok := fileOutput(r); ok && (out.Mode == "truncate" || out.Mode == "clobber" || out.Mode == "append") {
			d.overwrites(cwd, "this redirect", []word{d.read(r.Word)})
		}
	}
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
