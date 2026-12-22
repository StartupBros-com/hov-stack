package main

import (
	"fmt"
	"net"
	"path"
	"path/filepath"
	"slices"
	"strings"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// Deletes whose data is not a file in this machine's folders: a hosted database, a
// database on a server, a container volume, a repository on GitHub. No checkout, copy
// of unpushed work or home backup holds any of it.
const (
	ruleDatabase = "database"
	ruleVolume   = "volume"
)

// spelled gives each argument as far as the command writes it out: elsewhere stands
// for the parts only a running shell knows.
func (d *decider) spelled(run running) []string {
	args := make([]string, len(run.raw))
	for i, w := range run.raw {
		text, ok := d.handed(unslashed(w.Parts), "")
		if !ok {
			text = string(elsewhere)
		}
		args[i] = text
	}
	return args
}

// onlyAsked reports that the command names every one of these databases or volumes in
// HOV_GUARD_REMOVE. Names that arrive on standard input are never among them.
func (d *decider) onlyAsked(run running, names []string) bool {
	return !run.piped && !slices.ContainsFunc(names, func(name string) bool {
		return !slices.ContainsFunc(d.purpose, func(list string) bool {
			return slices.Contains(filepath.SplitList(list), name)
		})
	})
}

// The package runners that can start a package's tool.
var runners = map[string]bool{"npx": true, "pnpx": true, "bunx": true, "pnpm": true, "npm": true, "yarn": true, "bun": true}

// startedBy gives what a package's tool is handed, started by its name or through a
// package runner. A script of the same name (`pnpm run supabase`) is not read.
func startedBy(name string, args []string, tool string) ([]string, bool) {
	if name == tool {
		return args, true
	}
	options := []string{"-p", "--package", "--filter", "-F", "-C", "--dir", "--cwd", "--prefix", "--workspace"}
	if name != "pnpm" { // where -w is a switch
		options = append(options, "-w")
	}
	for verbs := 0; len(args) > 0; {
		if _, rest, ok := valueOption(args, options...); ok {
			args = rest
			continue
		}
		word := args[0]
		args = args[1:]
		switch {
		case strings.HasPrefix(word, "-"):
		case verbs == 0 && (word == "exec" || word == "dlx" || word == "x"):
			verbs++
		default:
			program, _, _ := strings.Cut(path.Base(word), "@")
			return args, program == tool
		}
	}
	return nil, false
}

// onThisMachine reports a database address whose host is this machine. A host the
// command does not write out is not.
func onThisMachine(address string) bool {
	_, host, _ := strings.Cut(address, "://")
	if end := strings.IndexAny(host, "/?#"); end >= 0 {
		host = host[:end]
	}
	host = host[strings.LastIndex(host, "@")+1:]
	if name, _, err := net.SplitHostPort(host); err == nil {
		host = name
	}
	return strings.EqualFold(host, "localhost") || net.ParseIP(strings.Trim(host, "[]")).IsLoopback()
}

// supabase refuses resetting a database that is not the local one, and deleting a
// project. A reset with none of these options is the local database's, rebuilt from the
// migrations in the repository.
func (d *decider) supabase(run running) {
	args, ok := startedBy(run.name, d.spelled(run), "supabase")
	if !ok {
		return
	}
	var words []string
	remote := false
	for len(args) > 0 {
		if value, rest, ok := valueOption(args, "--db-url"); ok {
			remote = remote || !onThisMachine(value)
			args = rest
			continue
		}
		if _, rest, ok := valueOption(args, "--project-ref"); ok {
			remote, args = true, rest
			continue
		}
		if _, rest, ok := valueOption(args, "--workdir", "--profile", "--output", "-o", "--dns-resolver", "--network-id", "--version", "--last", "--sql-paths", "--password", "-p"); ok {
			args = rest
			continue
		}
		switch arg := args[0]; {
		case arg == "--help" || arg == "-h":
			return
		case arg == "--linked" || arg == "--linked=true" || arg == "--remote" || strings.HasPrefix(arg, "--remote="):
			remote = true
		case !strings.HasPrefix(arg, "-"):
			words = append(words, arg)
		}
		args = args[1:]
	}
	if len(words) < 2 {
		return
	}
	switch words[0] + " " + words[1] {
	case "db reset":
		if remote {
			d.refuse(answer{Rule: ruleDatabase, Fixed: true}, refused,
				"`supabase db reset` on a hosted database drops everything in it and rebuilds only what the migrations hold. For the local database, leave out --linked, --remote, --project-ref and --db-url.", askFirst)
		}
	case "projects delete":
		d.refuse(answer{Rule: ruleDatabase, Fixed: true}, refused,
			"`supabase projects delete` deletes a hosted project with its database, files and logins.", askFirst)
	}
}

func (d *decider) dropdb(run running) {
	var names []string
	for args := d.spelled(run); len(args) > 0; {
		if _, rest, ok := valueOption(args, "-h", "--host", "-p", "--port", "-U", "--username", "--maintenance-db"); ok {
			args = rest
			continue
		}
		switch arg := args[0]; {
		case arg == "--help" || arg == "-?" || arg == "--version" || arg == "-V":
			return
		case !strings.HasPrefix(arg, "-"):
			names = append(names, arg)
		}
		args = args[1:]
	}
	if d.onlyAsked(run, names) {
		return
	}
	d.refuse(answer{Rule: ruleDatabase}, refused, "`dropdb` deletes a whole database, and nothing on this machine keeps a copy of it.",
		fmt.Sprintf("To do it on purpose, write its name out: %s=<name> dropdb <name>.", keep.Named))
}

// composeVolumes reports that docker compose is told to delete volumes. An option it
// does not know changes nothing about the ones it does.
func composeVolumes(args []string) bool {
	for len(args) > 0 && strings.HasPrefix(args[0], "-") {
		if _, rest, ok := valueOption(args, "-p", "--project-name", "-f", "--file", "--profile", "--ansi", "--progress", "--parallel", "--project-directory", "--env-file"); ok {
			args = rest
			continue
		}
		if try, _ := boolean(args[0], "--dry-run"); try {
			return false
		}
		args = args[1:]
	}
	if len(args) == 0 || args[0] != "down" && args[0] != "rm" {
		return false
	}
	down, gone := args[0] == "down", false
	for args = args[1:]; len(args) > 0 && args[0] != "--"; {
		if _, rest, ok := valueOption(args, "-t", "--timeout", "--rmi"); ok && down {
			args = rest
			continue
		}
		arg := args[0]
		args = args[1:]
		if nothing, _ := boolean(arg, "--dry-run", "--help", "-h"); nothing {
			return false
		}
		if on, ok := boolean(arg, "--volumes", "-v"); ok {
			gone = on
		} else if strings.HasPrefix(arg, "-") && !strings.HasPrefix(arg, "--") && strings.Contains(arg, "v") {
			gone = true // one word of several short options, as in -sfv or -vt 5
		}
	}
	return gone
}

// volumes refuses deleting container volumes, by name or along with the containers
// that use them.
func (d *decider) volumes(run running) {
	args := d.spelled(run)
	compose := run.name == "docker-compose"
	if !compose {
		args = dockerCommand(args)
		if len(args) < 2 {
			return
		}
		if args[0] == "compose" {
			compose, args = true, args[1:]
		}
	}
	refuse := func(lines ...string) {
		lines = append([]string{refused}, lines...)
		d.refuse(answer{Rule: ruleVolume}, append(lines,
			"What a volume holds, such as a database, has no other copy on this machine.",
			fmt.Sprintf("To delete one on purpose, write its name out: %s=<name> docker volume rm <name>.", keep.Named))...)
	}
	switch {
	case compose:
		if composeVolumes(args) {
			refuse("With -v (--volumes), docker compose also deletes the project's volumes. Leave the option off to keep them.")
		}
	case dockerHelp(args[2:]):
	case args[0] == "volume" && args[1] == "prune":
		refuse("`docker volume prune` deletes every volume that no container uses now, whoever made it.")
	case args[0] == "system" && args[1] == "prune":
		if slices.ContainsFunc(args, func(arg string) bool { on, _ := boolean(arg, "--volumes"); return on }) {
			refuse("With --volumes, `docker system prune` also deletes volumes that no container uses now, whoever made them. Leave the option off to keep them.")
		}
	case args[0] == "volume" && (args[1] == "rm" || args[1] == "remove"):
		names := slices.DeleteFunc(slices.Clone(args[2:]), func(arg string) bool { return strings.HasPrefix(arg, "-") })
		if !d.onlyAsked(run, names) {
			refuse()
		}
	}
}

// github refuses deleting a whole repository, with gh's own command or through the API.
func (d *decider) github(run running) {
	args := d.spelled(run)
	if len(args) < 2 {
		return
	}
	switch args[0] {
	case "repo":
		if args[1] == "delete" && !hasWord(run.args, "--help", "-h") {
			d.refuse(answer{Rule: ruleRepo, Fixed: true}, refused,
				"`gh repo delete` deletes a repository on GitHub with its issues, pull requests and releases.", askFirst)
		}
	case "api":
		deletes, address := false, ""
		for args = args[1:]; len(args) > 0; {
			if method, rest, ok := valueOption(args, "-X", "--method"); ok {
				deletes, args = strings.EqualFold(method, "DELETE"), rest
				continue
			}
			if _, rest, ok := valueOption(args, "-H", "--header", "-f", "--raw-field", "-F", "--field", "-q", "--jq", "-t", "--template", "-p", "--preview", "--cache", "--hostname", "--input"); ok {
				args = rest
				continue
			}
			if address == "" && !strings.HasPrefix(args[0], "-") {
				address = args[0]
			}
			args = args[1:]
		}
		if deletes && wholeRepository(address) {
			d.refuse(answer{Rule: ruleRepo, Fixed: true}, refused,
				"A DELETE on repos/<owner>/<name> deletes that repository on GitHub with its issues, pull requests and releases.", askFirst)
		}
	}
}

// What the API can delete right under a repository's address without deleting it.
var repositorySettings = map[string]bool{
	"automated-security-fixes": true, "immutable-releases": true, "interaction-limits": true, "lfs": true,
	"pages": true, "private-vulnerability-reporting": true, "subscription": true, "vulnerability-alerts": true,
}

// wholeRepository reports the API address of a repository, not of something in it.
// `repos/$R` counts: a variable there holds the owner and the name, so `repos/$R/pages`
// is that repository's site.
func wholeRepository(address string) bool {
	if _, rest, ok := strings.Cut(address, "://"); ok {
		_, address, _ = strings.Cut(rest, "/")
	}
	address, _, _ = strings.Cut(address, "?")
	address = strings.TrimPrefix(strings.Trim(address, "/"), "api/v3/")
	rest, ok := strings.CutPrefix(address, "repos/")
	if !ok {
		return false
	}
	owner, name, both := strings.Cut(rest, "/")
	if !both {
		return strings.ContainsRune(owner, elsewhere)
	}
	return !strings.Contains(name, "/") && !(owner == string(elsewhere) && repositorySettings[name])
}
