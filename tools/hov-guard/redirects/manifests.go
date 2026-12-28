package main

import (
	"cmp"
	"encoding/json"
	"regexp"
	"strings"

	"mvdan.cc/sh/v3/syntax"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

// kubectl delete -f and -k name files, and what goes is what the files name: often the
// namespace the rest of them lives in.

var (
	document = regexp.MustCompile(`(?m)^---.*$`)
	// The kind of an object stands at the start of a line, where the one of a reference does not.
	kindLine = regexp.MustCompile(`(?m)^kind\s*:\s*["']?([A-Za-z]+)`)
	nameLine = regexp.MustCompile(`(?m)^metadata:.*\n(?:[ \t]+.*\n)*?[ \t]+name\s*:\s*["']?([^\s"',}]+)`)
	listItem = regexp.MustCompile(`(?m)^\s*-\s+["']?([^\s"'#:]+)["']?\s*(?:#.*)?$`)
)

const (
	mostManifests = 200     // files that are looked at for one command
	mostManifest  = 1 << 20 // and how much of each
)

// manifests gives the text that a kubectl command is pointed at, as far as it can be read now.
func (d *decider) manifests(run running, l line, input shellInputData, sh *shell) string {
	var text strings.Builder
	left := mostManifests
	var read func(path string, built bool, depth int)
	read = func(path string, built bool, depth int) {
		if strings.ContainsRune(path, elsewhere) || strings.Contains(path, "://") || left <= 0 || depth > 5 {
			return
		}
		full, ok := spot(run.cwd, path)
		if !ok {
			return
		}
		info, err := os.Stat(full)
		if err != nil {
			return
		}
		if !info.IsDir() {
			if left--; info.Size() <= mostManifest {
				if content, err := os.ReadFile(full); err == nil {
					text.WriteString("---\n" + string(content) + "\n")
				}
			}
			return
		}
		if built { // a folder with a kustomization names its files, and other folders
			for _, name := range []string{"kustomization.yaml", "kustomization.yml", "Kustomization"} {
				if content, err := os.ReadFile(filepath.Join(full, name)); err == nil {
					left--
					for _, item := range listItem.FindAllStringSubmatch(string(content), -1) {
						if !filepath.IsAbs(item[1]) {
							read(full+"/"+item[1], true, depth+1)
						}
					}
				}
			}
			return
		}
		entries, _ := os.ReadDir(full)
		for _, entry := range entries {
			if ending := filepath.Ext(entry.Name()); ending == ".yaml" || ending == ".yml" || ending == ".json" {
				read(filepath.Join(full, entry.Name()), false, depth+1)
			}
		}
	}
	for _, o := range l.options {
		switch o.name {
		case "-k", "--kustomize":
			read(o.value, true, 0)
		case "-f", "--filename":
			if o.value != "-" {
				for _, path := range strings.Split(o.value, ",") {
					read(path, false, 0)
				}
				continue
			}
			text.WriteString("---\n" + input.text() + "\n")
			if input.pipe == nil {
				continue
			}
			if call, ok := input.pipe.Cmd.(*syntax.CallExpr); ok { // cat k8s/*.yaml |, kustomize build k8s |
				built := false
				for _, word := range d.filledAll(call.Args, sh) {
					switch said := d.read(word); {
					case !said.known || strings.HasPrefix(said.text, "-"):
					case said.text == "build" || said.text == "kustomize":
						built = true
					default:
						read(said.text, built, 0)
					}
				}
			}
		}
	}
	return text.String()
}

// object is what counts of a manifest in JSON.
type object struct {
	Kind     string
	Metadata struct{ Name string }
	Items    []object
}

// held finds the objects in manifests that hold data or other objects: what the most telling
// kind of them is, and the names of them all.
func held(manifests string) (kind string, names []string) {
	add := func(one object) {
		found := strings.ToLower(one.Kind)
		if kindNames[found] == "" {
			return
		}
		if kind == "" || kindNames[found] == "namespace" {
			kind = found
		}
		names = append(names, cmp.Or(one.Metadata.Name, "<name>"))
	}
	for _, text := range document.Split(strings.ReplaceAll(manifests, "\r\n", "\n"), -1) {
		var one object
		if strings.HasPrefix(strings.TrimSpace(text), "{") {
			if json.Unmarshal([]byte(text), &one) == nil {
				for _, item := range append(one.Items, one) {
					add(item)
				}
			}
			continue
		}
		if said := kindLine.FindStringSubmatch(text); said != nil {
			one.Kind = said[1]
		}
		if said := nameLine.FindStringSubmatch(text); said != nil {
			one.Metadata.Name = said[1]
		}
		add(one)
	}
	return kind, names
}
