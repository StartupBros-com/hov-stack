package main

import (
	"fmt"
	"path"
	"regexp"
	"slices"
	"strings"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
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
	elsewhereDocker = regexp.MustCompile(`\b(?:DOCKER_HOST|DOCKER_CONTEXT|CONTAINER_HOST|CONTAINER_CONNECTION)=`)
	thisFolder      = regexp.MustCompile("\\$PWD\\b|\\$\\{PWD\\}|\\$\\(pwd\\)|`pwd`")
	// folder[:options] behind the first colon that is not the one of C:\Users.
	mounted = regexp.MustCompile(`^((?:[A-Za-z]:[\\/])?[^:]+):(/[^:]*)(?::(.*))?$`)
)

// container reads the words in front of the program that a docker command runs, which is the
// last words of it.
func (d *decider) container(run running, words int, holds bool, sh *shell) *container {
	args := d.spelled(run)
	own := args[:max(0, len(args)-words)]
	for i, text := range own { // -v "$PWD:/work"
		if n := strings.Count(text, string(elsewhere)); n > 0 && run.cwd != "" && len(thisFolder.FindAllString(written(sh, run.raw[i]), -1)) == n {
			own[i] = strings.ReplaceAll(text, string(elsewhere), run.cwd)
		}
		if rest, ok := strings.CutPrefix(own[i], "~/"); ok && d.homeVar != "" && !d.homeless {
			own[i] = d.homeVar + "/" + rest
		}
	}
	in := &container{host: run.cwd, holds: holds, far: elsewhereDocker.MatchString(run.set)}
	if dockerLike[run.name] == "docker" {
		global := own[:max(0, len(own)-len(dockerCommand(own)))]
		in.far = in.far || slices.ContainsFunc(global, func(arg string) bool {
			name, _, _ := strings.Cut(arg, "=")
			return slices.Contains([]string{"-H", "--host", "-c", "--context", "--connection", "--url"}, name)
		})
		own = own[len(global):]
	}
	for len(own) > 0 {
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
	// The text of a script is read as if it ran where the container was started.
	if rest, ok := under(run.cwd, in.host); run.cwd == "" || ok && in.host != "" {
		if run.cwd = in.cwd; in.cwd != "" {
			run.cwd = path.Clean(in.cwd + rest)
		}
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
					volumes = append(volumes, m.from)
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
		if !inside || rest == "" || around.volume {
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
	}
	if len(volumes) > 0 && !d.onlyAsked(run, volumes) {
		d.refuse(answer{Rule: ruleVolume}, refused, fmt.Sprintf("This empties the volume %s from inside a container.", volumes[0]),
			"What a volume holds, such as a database, has no other copy on this machine.",
			keep.Meant("write its name out in front of the command: %s=%s ...", keep.Named, strings.Join(volumes, ":")))
		return true
	}
	if len(data) > 0 && !d.onlyAsked(run, data) {
		d.refuse(answer{Rule: ruleVolume}, refused, fmt.Sprintf("In a container that is running, %s is where a service keeps its data, mostly on a volume: no copy of it is made.", data[0]),
			keep.Meant("write the folder out in front of the command: %s=%s ...", keep.Named, strings.Join(data, ":")))
		return true
	}
	return false
}
