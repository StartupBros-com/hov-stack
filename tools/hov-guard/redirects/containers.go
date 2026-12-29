package main

import (
	"fmt"
	"path"
	"regexp"
	"slices"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// Files deleted from inside a container. Its own files go with it, but a folder of this
// system or a volume that it was given is the real one, and the rm stand-in is not in there
// to look or to keep a copy.

// mount is a folder of a container that lies outside it.
type mount struct {
	at     string // the folder in the container
	from   string // what it is outside: a folder, or the name of a volume
	volume bool
}

// container is what the command that runs a program in one says about it.
type container struct {
	mounts  []mount
	cwd     string // the folder the program starts in, "" when that is not said
	host    string // the folder here that the command is given in
	holds   bool   // it may have volumes the command does not name, because it was made before
	offline bool   // it has no network, so nothing but its files counts
	far     bool   // it runs on another machine, and so do the folders it was given
}

var (
	elsewhereDocker = regexp.MustCompile(`\b(DOCKER_HOST|DOCKER_CONTEXT|CONTAINER_HOST|CONTAINER_CONNECTION)=["']?([^\s"';&|)]*)`)
	// What stands behind docker exec, -e DOCKER_HOST=... too, is for the program in the container.
	startsInside = regexp.MustCompile(`(?s)\b(?:docker|podman|nerdctl)(?:-compose)?(?:\.exe)?["']?\s(?:.*?\s)??(?:exec|run|create)\s`)
	// The contexts that Docker's own installs make, and the addresses of a server that is here.
	dockerHere = regexp.MustCompile(`^(?:|default|desktop-linux|desktop-windows|rancher-desktop|orbstack|colima(?:-.*)?|rootless|podman-machine-default(?:-root)?|(?:unix|npipe|fd)://.*|tcp://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?)$`)
	// -itv ~/x:/x is -i -t -v ~/x:/x.
	bundled = regexp.MustCompile(`^-[itdPTq]+([vwue].*)$`)
	// The last word of the name of a volume whose files are made again.
	cacheVolume = regexp.MustCompile(`(?i)(?:^|[-_.])(?:caches?|node[-_]modules|pnpm[-_]store|venv|target|tmp|temp)$`)
	thisFolder  = regexp.MustCompile("\\$PWD\\b|\\$\\{PWD\\}|\\$\\(pwd\\)|`pwd`")
	// folder[:options] behind the first colon that is not the one of C:\Users.
	mounted = regexp.MustCompile(`^((?:[A-Za-z]:[\\/])?[^:]+):(/[^:]*)(?::(.*))?$`)
)

// placed is spelled with this folder and the home folder written out, where they are only the
// start or a part of a word: -v "$PWD:/work", -v ~/x:/x, -f "$(pwd)/k8s".
func (d *decider) placed(raw []*syntax.Word, cwd string, sh *shell) []string {
	args := d.spelled(running{raw: raw})
	for i, text := range args {
		if n := strings.Count(text, string(elsewhere)); n > 0 && cwd != "" && len(thisFolder.FindAllString(written(sh, raw[i]), -1)) == n {
			args[i] = strings.ReplaceAll(text, string(elsewhere), cwd)
		}
		if rest, ok := strings.CutPrefix(args[i], "~"); ok && (rest == "" || strings.ContainsRune("/:", rune(rest[0]))) && d.homeVar != "" && !d.homeless {
			args[i] = d.homeVar + rest
		}
	}
	return args
}

// container reads the words in front of the program that a docker command runs, which is the
// last words of it.
func (d *decider) container(run running, words int, holds bool, sh *shell) *container {
	args := d.placed(run.raw, run.cwd, sh)
	own := args[:max(0, len(args)-words)]
	in := &container{host: run.cwd, holds: holds}
	set := map[string]string{}
	before := run.set
	if at := startsInside.FindStringIndex(strings.TrimPrefix(before, sh.env)); at != nil {
		before = before[:len(before)-len(strings.TrimPrefix(before, sh.env))+at[1]]
	}
	for _, said := range elsewhereDocker.FindAllStringSubmatch(before, -1) { // the last one counts
		set[said[1]] = said[2]
	}
	for _, server := range set {
		in.far = in.far || !dockerHere.MatchString(server)
	}
	if dockerLike[run.name] != "" {
		global := own[:max(0, len(own)-len(dockerCommand(own)))]
		own = own[len(global):]
		for len(global) > 0 {
			value, rest, ok := valueOption(global, "-H", "--host", "-c", "--context", "--connection", "--url")
			if in.far = in.far || ok && !dockerHere.MatchString(value); !ok {
				rest = global[1:]
			}
			global = rest
		}
	}
	for len(own) > 0 {
		if m := bundled.FindStringSubmatch(own[0]); m != nil {
			own = append([]string{"-" + m[1]}, own[1:]...)
		}
		if value, rest, ok := valueOption(own, "-v", "--volume"); ok {
			if m := mounted.FindStringSubmatch(value); m != nil && !slices.Contains(strings.Split(m[3], ","), "ro") {
				in.gets(run.cwd, m[1], m[2])
			}
			own = rest
		} else if value, rest, ok := valueOption(own, "--mount"); ok {
			said := map[string]string{}
			for _, field := range strings.Split(value, ",") {
				name, value, given := strings.Cut(field, "=")
				if !given {
					value = "true"
				}
				said[name] = value
			}
			from, at := said["source"]+said["src"], said["target"]+said["destination"]+said["dst"]
			if from != "" && said["readonly"] != "true" && said["ro"] != "true" {
				in.gets(run.cwd, from, at)
			}
			own = rest
		} else if value, rest, ok := valueOption(own, "-w", "--workdir"); ok {
			if path.IsAbs(value) {
				in.cwd = path.Clean(value)
			}
			own = rest
		} else if _, rest, ok := valueOption(own, "--volumes-from"); ok {
			in.holds, own = true, rest
		} else {
			own = own[1:]
		}
	}
	return in
}

// gets adds a folder or a volume that the container is given.
func (in *container) gets(cwd, from, at string) {
	if strings.ContainsRune(from+at, elsewhere) || !path.IsAbs(at) {
		return
	}
	m := mount{at: path.Clean(at), from: from, volume: !strings.ContainsAny(from, `/\`) && !strings.HasPrefix(from, ".")}
	if !m.volume {
		full, ok := spot(cwd, from)
		if !ok {
			return
		}
		m.from = filepath.Clean(full)
	}
	in.mounts = append(in.mounts, m)
}

// under gives what is left of a path below a folder, "" for the folder itself.
func under(path, folder string) (rest string, ok bool) {
	if path == folder {
		return "", true
	}
	rest, ok = strings.CutPrefix(path, strings.TrimSuffix(folder, "/")+"/")
	return "/" + rest, ok
}

// filesInside judges an rm or a find that runs in a container.
func (d *decider) filesInside(run running, sh *shell) {
	in := d.within
	if in == nil {
		return
	}
	run.within, run.away, run.skip, run.piped = in, true, "", false
	switch run.name {
	case "rm":
		d.remove(run)
	case "find":
		d.find(run, sh)
	}
}

// keepsData reports a folder of a container that is a service's data by its name. In a
// container that is meant to last, such a folder is a volume.
func keepsData(folder string) bool {
	parts := strings.Split(folder, "/")
	if len(parts) < 2 || keep.Disposable(folder) || madeAgain.MatchString(folder) || parts[1] == "tmp" {
		return false
	}
	return dataFolder(path.Base(folder)) || len(parts) > 4 && parts[1] == "var" && parts[2] == "lib" && dataNames[parts[3]]
}

// judgeInside is judge for folders of a container: the ones it was given are looked up here.
func (d *decider) judgeInside(run running, folders []string, extra ...string) bool {
	in := run.within
	var here, volumes, data []string
	for _, folder := range folders {
		var around *mount
		for i, m := range in.mounts {
			if _, below := under(m.at, folder); below { // the whole of it, or a folder around it
				if m.volume {
					if !cacheVolume.MatchString(m.from) && path.Base(m.at) != "node_modules" {
						volumes = append(volumes, m.from)
					}
				} else {
					here = append(here, m.from)
				}
				around = &in.mounts[i]
			} else if _, inside := under(folder, m.at); inside && (around == nil || len(around.at) < len(m.at)) {
				around = &in.mounts[i]
			}
		}
		if around == nil {
			if in.holds && keepsData(folder) {
				data = append(data, folder)
			}
			continue
		}
		rest, inside := under(folder, around.at)
		if !inside || rest == "" {
			continue
		}
		if around.volume {
			if !cacheVolume.MatchString(around.from) && keepsData(folder) {
				data = append(data, folder)
			}
			continue
		}
		full := strings.TrimSuffix(around.from, "/") + rest
		if pattern := path.Base(full); strings.ContainsAny(pattern, "*?[") && !in.far && !d.away {
			here = append(here, matching(path.Dir(full), pattern)...)
		} else {
			here = append(here, full)
		}
	}
	if len(here) > 0 {
		judge := d.removal
		if in.far {
			judge = farRemoval
		}
		v := judge(in.host, here, strings.Join(d.purpose, string(filepath.ListSeparator)))
		d.cleared = append(d.cleared, v.Cleared...)
		if v.Reason != "" {
			d.explained(v, append([]string{refused, "The container was given this folder, so what it deletes there is gone here."}, extra...))
			return true
		}
		// A delete here is copied first. One from inside a container is not.
		here = slices.DeleteFunc(here, func(folder string) bool {
			for _, m := range in.mounts { // .venv/lib/x/data
				if below, ok := under(folder, m.from); ok && keep.Disposable(below) {
					return true
				}
			}
			entries, _ := os.ReadDir(folder)
			parts := strings.Split(folder, "/") // its own name, and those of the two around it
			return in.far || len(entries) == 0 || !keepsData("/"+strings.Join(parts[max(0, len(parts)-3):], "/")) || d.where.Temporary(folder)
		})
		if len(here) > 0 && !d.onlyAsked(run, here) {
			d.refuse(answer{Rule: ruleVolume}, refused, fmt.Sprintf("The container was given %s, a folder here that is named for data. What is deleted from inside a container is gone at once: no copy of it is made.", here[0]),
				keep.Meant("write the folder out in front of the command: %s=%s ...", keep.Named, strings.Join(here, string(filepath.ListSeparator))))
			return true
		}
	}
	if len(volumes) > 0 && !d.onlyAsked(run, volumes) {
		d.refuse(answer{Rule: ruleVolume}, refused, fmt.Sprintf("This empties the volume %s from inside a container.", volumes[0]),
			"What a volume holds, such as a database, has no other copy on this machine.",
			keep.Meant("write its name out in front of the command: %s=%s ...", keep.Named, strings.Join(volumes, ":")))
		return true
	}
	if len(data) > 0 && !d.onlyAsked(run, data) {
		d.refuse(answer{Rule: ruleVolume}, refused, fmt.Sprintf("In this container, %s is where a service keeps its data, mostly on a volume: no copy of it is made.", data[0]),
			keep.Meant("write the folder out in front of the command: %s=%s ...", keep.Named, strings.Join(data, ":")))
		return true
	}
	return false
}
