package main

import (
	"fmt"
	"os"
	"strings"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/standin"
)

// `make deploy` names no server. So this program is also installed as a link called
// hcloud, terraform or tofu in the folder of the stand-ins, where a Makefile or a script
// that calls one of them reaches it first. It judges that call as the hook judges one an
// agent types, then hands it on to the real program unchanged.
var cloudTools = map[string]bool{"hcloud": true, "terraform": true, "tofu": true}

func cloud(name string, args []string) {
	const depth = "HOV_GUARD_CLOUD_DEPTH"
	if os.Getenv("HOV_GUARD_RM") == "off" { // hands every call on, as it does for rm
		standin.Next(name, depth, args)
	}
	command := name
	for _, arg := range args {
		command += " " + quoted(arg)
	}
	if list := os.Getenv("HOV_GUARD_REMOVE"); list != "" {
		command = "HOV_GUARD_REMOVE=" + quoted(list) + " " + command
	}
	cwd, _ := os.Getwd()
	// A byte that is not text cannot be part of what these tools act on.
	command = strings.ToValidUTF8(command, "?")
	if a := answered(request{Command: command, Cwd: cwd}, name); a.Decision == "deny" {
		fmt.Fprintln(os.Stderr, a.Message)
		os.Exit(1)
	}
	standin.Next(name, depth, args)
}

func quoted(word string) string {
	return "'" + strings.ReplaceAll(word, "'", `'\''`) + "'"
}
