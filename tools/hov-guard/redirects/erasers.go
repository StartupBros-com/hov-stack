package main

import (
	"fmt"
	"regexp"
	"slices"
	"strings"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// starts gives the check that one of these options is among the arguments, alone or
// with a value attached.
func starts(options ...string) func(args []word) bool {
	return func(args []word) bool {
		return slices.ContainsFunc(args, func(a word) bool {
			name, _, _ := strings.Cut(a.text, "=")
			return a.known && slices.Contains(options, name)
		})
	}
}

// overwritesBlocks reports badblocks' -w, which writes test patterns over the whole disk.
// Without it badblocks reads, or with -n puts back what it found.
func overwritesBlocks(args []word) bool {
	return slices.ContainsFunc(args, func(a word) bool {
		if !a.known || len(a.text) < 2 || a.text[0] != '-' {
			return false
		}
		letters := a.text
		if k := strings.IndexAny(letters, "bcdeiopt"); k >= 0 { // these take a value
			letters = letters[:k]
		}
		return strings.Contains(letters, "w")
	})
}

var ddrescueValued = []string{"-a", "--min-read-rate", "-b", "--sector-size", "-c", "--cluster-size", "-e", "--max-errors",
	"-E", "--max-error-rate", "-F", "--fill-mode", "-H", "--test-mode", "-i", "--input-position", "-K", "--skip-size",
	"-m", "--domain-mapfile", "-o", "--output-position", "-r", "--retry-passes", "-s", "--size", "-T", "--timeout",
	"-x", "--extend-outfile", "-Z", "--max-read-rate", "--cpass", "--delay-slow", "--log-events", "--log-rates", "--log-reads",
	"--mapfile-interval", "--max-read-errors", "--max-slow-reads", "--pause-on-error", "--pause-on-pass"}

// rescuedTo gives the file ddrescue writes: the one after the file it reads.
func rescuedTo(args []word) []word {
	var operands []word
	for i := 0; i < len(args); i++ {
		switch a := args[i]; {
		case a.known && slices.Contains(ddrescueValued, a.text):
			i++
		case !a.known || !strings.HasPrefix(a.text, "-"):
			operands = append(operands, a)
		}
	}
	if len(operands) < 2 {
		return nil
	}
	return operands[1:2]
}

var controller = regexp.MustCompile(`^/dev/(nvme\d+)$`)

// namespaces gives every disk behind an NVMe controller. It is a variable for the tests.
var namespaces = func(name string) (disks []string) {
	entries, _ := os.ReadDir("/dev")
	for _, e := range entries {
		if n, ok := strings.CutPrefix(e.Name(), name+"n"); ok && !strings.Contains(n, "p") {
			disks = append(disks, "/dev/"+e.Name())
		}
	}
	return disks
}

// disksOf gives the disks behind a device that is not one itself but erases them: an NVMe
// controller, and the generic device beside every SCSI disk. On another machine nothing
// can be listed, and a controller stands for its first disk.
func (d *decider) disksOf(args []word) []word {
	args = slices.Clone(args)
	for i, a := range args {
		if !a.known {
			continue
		}
		if m := controller.FindStringSubmatch(a.text); m != nil {
			if !d.away {
				for _, disk := range namespaces(m[1]) {
					args = append(args, word{text: disk, known: true})
				}
			}
			args[i].text += "n1"
		} else if name, ok := strings.CutPrefix(a.text, "/dev/sg"); ok && !d.away {
			if disks, _ := filepath.Glob("/sys/class/scsi_generic/sg" + name + "/device/block/*"); len(disks) > 0 {
				args[i].text = "/dev/" + filepath.Base(disks[0])
			}
		}
	}
	return args
}

// btrfs refuses deleting a subvolume that the command does not also name in
// HOV_GUARD_REMOVE. A snapshot is one too, and is told by its name: pruning is routine.
func (d *decider) btrfs(run running) {
	args := d.spelled(run)
	for len(args) > 0 && strings.HasPrefix(args[0], "-") {
		args = args[1:]
	}
	// btrfs takes any start of a command that is not another one's.
	if len(args) < 3 || !strings.HasPrefix(args[0], "su") || !strings.HasPrefix("subvolume", args[0]) ||
		!strings.HasPrefix(args[1], "d") || !strings.HasPrefix("delete", args[1]) {
		return
	}
	names := slices.DeleteFunc(args[2:], func(arg string) bool {
		return strings.HasPrefix(arg, "-") || strings.Contains(strings.ToLower(arg), "snap")
	})
	if len(names) == 0 || d.onlyAsked(run, names) {
		return
	}
	d.refuse(answer{Rule: ruleVolume}, refused, "`btrfs subvolume delete` deletes a subvolume with everything on it, and nothing brings it back.",
		keep.Meant("name it: %s=<path> btrfs subvolume delete <path>.", keep.Named))
}

var (
	diskutilVerbs = []string{"erasedisk", "erasevolume", "eraseoptical", "zerodisk", "randomdisk", "secureerase",
		"partitiondisk", "splitpartition", "mergepartitions", "reformat"}
	diskutilGroups = map[string][]string{
		"apfs":        {"deletecontainer", "deletevolume", "erasevolume", "deletevolumegroup"},
		"corestorage": {"delete", "deletevolume"},
		"cs":          {"delete", "deletevolume"},
		"appleraid":   {"create", "delete"},
		"ar":          {"create", "delete"},
	}
	macDisk = regexp.MustCompile(`^(?:/dev/)?r?disk\d+(?:s\d+)*$`)
)

// diskutil refuses erasing a disk, a volume or a container on a Mac that the command does
// not also name in HOV_GUARD_REMOVE. It takes names as well as devices, so whether the
// disk is there is not looked up.
func (d *decider) diskutil(run running) {
	args := d.spelled(run)
	if len(args) < 2 {
		return
	}
	verb := strings.ToLower(args[0])
	if !slices.Contains(diskutilVerbs, verb) && !slices.Contains(diskutilGroups[verb], strings.ToLower(args[1])) {
		return
	}
	disk := args[len(args)-1]
	if i := slices.IndexFunc(args, macDisk.MatchString); i >= 0 {
		disk = args[i]
	}
	if d.onlyAsked(run, []string{disk}) {
		return
	}
	d.refuse(answer{Rule: ruleDisk, Target: disk}, unwritten,
		fmt.Sprintf("`diskutil %s` erases %s with everything on it, and nothing brings it back.", args[0], disk),
		keep.Meant("set %s=%s on the command you ran.", keep.Named, disk))
}

// shrink refuses cutting the end off a logical volume whose file system is not made
// smaller first.
func (d *decider) shrink(run running) {
	var names []string
	shorter := run.name == "lvreduce"
	for args := d.spelled(run); len(args) > 0; {
		if size, rest, ok := valueOption(args, "-L", "--size", "-l", "--extents"); ok {
			shorter = shorter || strings.HasPrefix(size, "-")
			args = rest
			continue
		}
		switch arg := args[0]; {
		case slices.Contains([]string{"-r", "--resizefs", "-t", "--test", "--help", "-h"}, arg):
			return
		case !strings.HasPrefix(arg, "-"):
			names = append(names, arg)
		}
		args = args[1:]
	}
	if !shorter || d.onlyAsked(run, names) {
		return
	}
	d.refuse(answer{Rule: ruleVolume}, unwritten,
		"This cuts the end off a volume, with whatever the file system on it keeps there. With -r (--resizefs) the file system is made smaller first.",
		keep.Meant("name the volume: %s=<name> %s ... <name>.", keep.Named, run.name))
}
