package main

import (
	"path"
	"slices"
	"strconv"
	"strings"
)

// Consume a known value option, including --long=value and -xvalue. An
// operand named like a command or another flag is still just an operand.
func valueOption(args []string, names ...string) (string, []string, bool) {
	for _, name := range names {
		suffix, ok := strings.CutPrefix(args[0], name)
		switch {
		case !ok:
		case suffix == "":
			if len(args) > 1 {
				return args[1], args[2:], true
			}
		case strings.HasPrefix(suffix, "="):
			return suffix[1:], args[1:], true
		case len(name) == 2:
			return suffix, args[1:], true
		}
	}
	return "", args, false
}

// boolean reads a switch as Docker's commands do: alone, or with =<value>.
func boolean(arg string, names ...string) (value, ok bool) {
	name, text, given := strings.Cut(arg, "=")
	if !slices.Contains(names, name) {
		return false, false
	}
	if !given {
		return true, true
	}
	value, err := strconv.ParseBool(text)
	return value, err == nil
}

func (a *assessment) docker(tool string, args []string, input shellInputData) {
	if a.dockerRemoval(tool, args, input) {
		a.loss("infrastructure")
	} else {
		a.review("infrastructure")
	}
}

// Programs that take docker's own commands, with what docker calls the same one.
var dockerLike = map[string]string{
	"docker": "docker", "podman": "docker", "nerdctl": "docker",
	"docker-compose": "docker-compose", "podman-compose": "docker-compose",
}

// The commands of docker and its like that this file and boxed read, and the usual others:
// where one of these stands, the global options are over.
var dockerCommands = set(`attach build builder buildx compose container context cp create exec image images info
	inspect kill kube load login logs machine network pod ps pull push restart rm rmi run save secret start
	stop system tag top update version volume wait`)

// dockerCommand gives the words from docker's own command on, past its global options.
// Podman and nerdctl have dozens of their own, so one that is not known here is skipped
// too, with the word behind it unless that is a command.
func dockerCommand(args []string) []string {
	for len(args) > 0 && strings.HasPrefix(args[0], "-") {
		if args[0] == "--help" || args[0] == "-h" || args[0] == "--version" || args[0] == "-v" {
			break
		}
		if _, rest, ok := valueOption(args, "--context", "-c", "--host", "-H", "--config", "--log-level", "-l", "--connection", "--url"); ok {
			args = rest
			continue
		}
		_, on := boolean(args[0], "-D", "--debug", "--tls", "--tlsverify", "--remote", "-r")
		single := on || strings.Contains(args[0], "=")
		args = args[1:]
		if !single && len(args) > 0 && !strings.HasPrefix(args[0], "-") && !dockerCommands[args[0]] {
			args = args[1:]
		}
	}
	return args
}

func (a *assessment) dockerRemoval(tool string, args []string, input shellInputData) bool {
	if tool == "docker-compose" {
		return a.compose(args, input)
	}
	args = dockerCommand(args)
	if len(args) < 2 {
		return false
	}
	switch args[0] {
	case "compose":
		return a.compose(args[1:], input)
	case "exec":
		a.containerExec(args[1:], input, false)
	case "container":
		if args[1] == "exec" {
			a.containerExec(args[2:], input, false)
		}
	case "volume":
		if args[1] == "rm" || args[1] == "remove" {
			return !slices.Contains(options(args[2:]), "--help")
		}
		return args[1] == "prune" && !dockerHelp(args[2:])
	case "system":
		return args[1] == "prune" && !dockerHelp(args[2:])
	}
	return false
}

// A filter narrows a prune, it doesn't turn it into a preview. Its value
// can look like an option, just like a project name.
func dockerHelp(args []string) bool {
	for len(args) > 0 {
		if _, rest, ok := valueOption(args, "--filter"); ok {
			args = rest
			continue
		}
		switch args[0] {
		case "--help":
			return true
		case "--":
			return false
		}
		args = args[1:]
	}
	return false
}

// Compose accepts project options on both sides of the verb. Don't guess
// the arity of unknown options or search through another service's argv.
func (a *assessment) compose(args []string, input shellInputData) bool {
	verb := ""
	volumes, images := false, false
	for len(args) > 0 {
		if _, rest, ok := valueOption(args, "-p", "-f", "--file", "--project-name", "--profile", "--ansi", "--progress", "--parallel", "--project-directory", "--env-file"); ok && !(verb == "rm" && strings.HasPrefix(args[0], "-f")) {
			args = rest
			continue
		}
		if _, rest, ok := valueOption(args, "-c", "--context", "-H", "--host"); ok && verb == "" { // docker-compose has Docker's own
			args = rest
			continue
		}
		arg := args[0]
		switch {
		case arg == "--dry-run=false", arg == "--compatibility", arg == "--all-resources":
		case verb == "":
			switch arg {
			case "down", "rm":
				verb = arg
			case "exec":
				a.containerExec(args[1:], input, true)
				return false
			default:
				return false
			}
		case arg == "--":
			return volumes || images
		case arg == "--volumes", arg == "--volumes=true", arg == "-v", arg == "-v=true":
			volumes = true
		case arg == "--volumes=false", arg == "-v=false":
			volumes = false
		case verb == "rm" && (arg == "--force" || arg == "--stop"):
		case verb == "rm" && strings.HasPrefix(arg, "-") && strings.Trim(arg[1:], "fsv") == "":
			volumes = volumes || strings.Contains(arg, "v")
		case verb == "down" && arg == "--remove-orphans":
		case arg == dynamic:
			return false
		case strings.HasPrefix(arg, "-"):
			if _, rest, ok := valueOption(args, "-t", "--timeout"); ok && verb == "down" {
				args = rest
				continue
			}
			if value, rest, ok := valueOption(args, "--rmi"); ok && verb == "down" && (value == "local" || value == "all") {
				images, args = true, rest
				continue
			}
			return false
		}
		args = args[1:]
	}
	return volumes || images
}

// Only exec has a known command slot; a run image can supply an entrypoint.
func (a *assessment) containerExec(args []string, input shellInputData, compose bool) {
	interactive := compose
	for len(args) > 0 && strings.HasPrefix(args[0], "-") {
		if m := bundled.FindStringSubmatch(args[0]); m != nil { // -itu root
			interactive = interactive || strings.Contains(strings.TrimSuffix(args[0], m[1]), "i")
			args = append([]string{"-" + m[1]}, args[1:]...)
		}
		if _, rest, ok := valueOption(args, "-u", "--user", "-w", "--workdir", "-e", "--env", "--env-file", "--index", "--detach-keys"); ok {
			args = rest
			continue
		}
		switch arg := args[0]; {
		case arg == "--interactive" || arg == "--interactive=true":
			interactive = true
		case arg == "--interactive=false":
			interactive = false
		case !strings.HasPrefix(arg, "--") && strings.Trim(arg[1:], "itdT") == "":
			interactive = interactive || strings.Contains(arg, "i")
		case arg == "--tty" || arg == "--no-tty" || arg == "--detach" || arg == "--privileged":
		default:
			return
		}
		args = args[1:]
	}
	if len(args) < 2 || args[0] == dynamic {
		return
	}
	if !interactive {
		input = shellInputData{}
	}
	tool := path.Base(args[1])
	if isSQLClient(tool) {
		a.sql(tool, args[2:], input)
	} else {
		a.inside, a.fed = args[1:], input
	}
}
