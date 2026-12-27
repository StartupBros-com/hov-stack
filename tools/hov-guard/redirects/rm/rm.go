// Package rm is the stand-in for rm. A program installed under that name, in a folder of
// its own that goes ahead of the real one on PATH, is reached by a script that calls rm
// and by every script that script starts. It refuses a recursive removal the keep package
// says cannot be got back, and hands every other call to the next rm on PATH with its
// arguments unchanged. If the check itself fails on a recursive removal, the call is
// refused and says so: a check that fails quietly protects nothing.
//
// Run under the name hov-rm it only answers whether the same arguments would be
// refused, and removes nothing.
package rm

import (
	"fmt"
	"strings"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/standin"
)

const (
	switchVar = "HOV_GUARD_RM"       // "off" hands every call straight to the next rm
	namedVar  = keep.Named           // folders to remove on purpose, separated like PATH
	depthVar  = "HOV_GUARD_RM_DEPTH" // how many times this stand-in has passed one call on
	askName   = "hov-rm"             // the name under which this program only answers
	fault     = "fault"              // the reason given when the check itself failed
	adrift    = "adrift"             // the reason given when a relative path has no folder to start from
)

// removal is the check. A variable so a test can make it fail.
var removal = func(cwd string, operands []string, onPurpose string) keep.Verdict {
	return keep.Here().Removal(cwd, operands, onPurpose)
}

// Main answers a call made under the given name.
func Main(name string, args []string) {
	if name == askName {
		v := judge(args)
		if v.Reason == "" {
			fmt.Println("hov-guard would let this rm run.")
			return
		}
		fmt.Print(message(v, "hov-guard would refuse this rm."))
		os.Exit(1)
	}
	if os.Getenv(switchVar) != "off" {
		v := judge(args)
		if v.Reason != "" {
			// Printed first: nothing that goes wrong with the record may hold it back.
			fmt.Fprint(os.Stderr, message(v, "rm: hov-guard refused this rm. Nothing was removed."))
			record(v, "")
			os.Exit(1)
		}
		// A folder removed on purpose is counted too: a refusal that is overridden
		// every time it fires protects nothing.
		for _, cleared := range v.Cleared {
			record(cleared, "override")
		}
	}
	standin.Next("rm", depthVar, args)
}

// judge returns the refusal for this call, or a zero Verdict. A check that fails
// part-way has judged nothing, and the call is refused for that reason.
func judge(args []string) (v keep.Verdict) {
	recursive, operands := parse(args)
	if !recursive || len(operands) == 0 {
		return keep.Verdict{}
	}
	defer func() {
		if recover() != nil {
			v = keep.Verdict{Reason: fault, Path: strings.Join(operands, " ")}
		}
	}()
	cwd, err := os.Getwd()
	if err != nil {
		// The folder this call runs in is gone or cannot be named, so a relative path
		// cannot be placed. One that still leads somewhere would go by unjudged.
		var unplaced []string
		for _, operand := range operands {
			if _, err := os.Lstat(operand); err == nil && !filepath.IsAbs(operand) {
				unplaced = append(unplaced, operand)
			}
		}
		if len(unplaced) > 0 {
			return keep.Verdict{Reason: adrift, Path: strings.Join(unplaced, " ")}
		}
	}
	return removal(cwd, operands, os.Getenv(namedVar))
}

// parse reads rm's arguments the way GNU rm does: options may follow paths, and "--"
// ends them. BSD rm takes a dash word after the first path as a path; reading it as an
// option here can only make this check look at a call that BSD rm would fail.
func parse(args []string) (recursive bool, operands []string) {
	for i, arg := range args {
		switch {
		case arg == "--":
			return recursive, append(operands, args[i+1:]...)
		case strings.HasPrefix(arg, "--"):
			// GNU accepts any prefix of a long option, and only --recursive starts with r.
			if name, _, _ := strings.Cut(arg, "="); len(name) > 2 && strings.HasPrefix("--recursive", name) {
				recursive = true
			}
		case len(arg) > 1 && arg[0] == '-':
			if strings.ContainsAny(arg, "rR") {
				recursive = true
			}
		default:
			operands = append(operands, arg)
		}
	}
	return recursive, operands
}

func message(v keep.Verdict, first string) string {
	var b strings.Builder
	line := func(format string, a ...any) { fmt.Fprintf(&b, format+"\n", a...) }
	line("%s", first)
	if v.Reason == adrift {
		line("rm: The folder this command ran in is gone, so these paths could not be placed and were not checked: %s", v.Path)
		line("rm: Run it again from a folder that exists, or give each path in full.")
		return b.String()
	}
	if v.Reason == fault {
		line("rm: Its own check failed before it could judge these paths: %s", v.Path)
		line("rm: That is a fault in hov-guard, not in the command. Print each path and check it is the folder you meant.")
		line("rm: Then set %s=off on the command you ran to run it unchecked, and report the fault.", switchVar)
		return b.String()
	}
	for _, sentence := range keep.Explain(v) {
		line("rm: %s", sentence)
	}
	if only := keep.OnlyHere(v); only != "" {
		line("rm: %s", only)
	}
	return b.String()
}

// record notes a refusal in the file keep.Record writes. With a way through named, the
// row is about a refusal that was cleared, and what was refused goes in "cleared".
func record(v keep.Verdict, through string) {
	cwd, _ := os.Getwd()
	row := map[string]any{"via": "rm", "reason": v.Reason, "path": v.Path, "all": v.All, "cwd": cwd}
	if through != "" {
		row["reason"], row["cleared"] = through, v.Reason
	}
	keep.Record(row)
}
