package main

import (
	"cmp"
	"encoding/json"
	"regexp"
	"slices"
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
	deep := slices.ContainsFunc(l.options, func(o option) bool { return (o.name == "-R" || o.name == "--recursive") && o.value != "false" })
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
			if left--; info.Mode().IsRegular() && info.Size() <= mostManifest {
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
			if ending := filepath.Ext(entry.Name()); ending == ".yaml" || ending == ".yml" || ending == ".json" || deep && entry.IsDir() {
				read(filepath.Join(full, entry.Name()), false, depth+1)
			}
		}
	}
	files := func(redirs []*syntax.Redirect) { // < k8s/all.yaml
		for _, r := range redirs {
			if r.Op == syntax.RdrIn && (r.N == nil || r.N.Value == "0") {
				if from := d.read(r.Word); from.known {
					read(from.text, false, 0)
				}
			}
		}
	}
	// passed reads what comes out of the left side of a pipe, when that is what went in.
	var passed func(st *syntax.Stmt) bool
	passed = func(st *syntax.Stmt) bool {
		if pipe, ok := st.Cmd.(*syntax.BinaryCmd); ok {
			return pipe.Op == syntax.Pipe && passed(pipe.X) && passed(pipe.Y)
		}
		call, ok := st.Cmd.(*syntax.CallExpr)
		if !ok || len(call.Args) == 0 {
			return false
		}
		words, built := d.filledAll(call.Args, sh), false
		switch d.read(words[0]).text {
		case "cat", "sed", "envsubst", "tee":
		case "kustomize":
			built = true
		case "kubectl":
			if built = len(words) > 1 && d.read(words[1]).text == "kustomize"; !built {
				return false
			}
		default: // yq, grep and helm choose what they print
			return false
		}
		files(d.filledRedirs(st.Redirs, sh))
		for _, r := range st.Redirs {
			if r.Hdoc != nil {
				text.WriteString("---\n" + r.Hdoc.Lit() + "\n")
			}
		}
		for _, word := range words[1:] {
			if said := d.read(word); said.known && !strings.HasPrefix(said.text, "-") {
				read(said.text, built, 0)
			}
		}
		return true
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
			files(input.redirs)
			if input.pipe != nil {
				before := text.Len()
				if !passed(input.pipe) {
					return text.String()[:before]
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
	texts := document.Split(strings.ReplaceAll(manifests, "\r\n", "\n"), -1)
	for i := 0; i < len(texts); i++ {
		var one object
		text := texts[i]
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
		if strings.HasSuffix(one.Kind, "List") {
			texts = append(texts, itemsOf(text)...)
			continue
		}
		if said := nameLine.FindStringSubmatch(text); said != nil {
			one.Metadata.Name = said[1]
		}
		add(one)
	}
	return kind, names
}

// itemsOf gives the objects of a list as documents of their own.
func itemsOf(text string) (items []string) {
	_, text, _ = strings.Cut("\n"+text, "\nitems:")
	start := -1 // where the dash of an item stands
	for _, line := range strings.Split(text, "\n")[1:] {
		bare := strings.TrimLeft(line, " ")
		at := len(line) - len(bare)
		switch dash := strings.HasPrefix(bare, "- "); {
		case bare == "":
		case dash && start < 0, dash && at == start:
			start = at
			items = append(items, bare[2:]+"\n")
		case start < 0 || at <= start:
			return items
		default:
			items[len(items)-1] += line[min(at, start+2):] + "\n"
		}
	}
	return items
}
