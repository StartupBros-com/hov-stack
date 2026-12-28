package git

import (
	"cmp"
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/hcl"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

const (
	looking = 10 * time.Second // the longest a push waits for this check
	walked  = 100              // the commits that are searched for the one that did it, newest first
	texts   = 32 << 20         // the most Terraform text that is read at once
)

// removes is what a push takes out of a Terraform configuration that holds data. Nothing
// goes when it is pushed. But the next apply destroys what the configuration no longer names,
// a pipeline or HCP Terraform may run it, and whoever approves it sees a plan, not this
// change: the push is the last step an agent takes itself. A server commented out "for now",
// so that something else could be deployed, was lost that way.
//
// It compares what is pushed with the commits of the remotes that it starts from. For a push
// without a change to Terraform that is one call to git. An ordinary push is not held up by a
// check that fails, and a partial clone does not fetch for it.
func (c call) removes(o parsed, refs []string, mirror bool) (lost *loss) {
	defer func() {
		if recover() != nil {
			lost = nil
		}
	}()
	if o.short['d'] || o.has("--delete") {
		return nil
	}
	c.env = append(c.env[:len(c.env):len(c.env)], "GIT_NO_LAZY_FETCH=1")
	r := removal{call: c, until: time.Now().Add(looking), blobs: map[string][]hcl.Block{}, seen: map[hcl.Key]bool{}}
	for _, source := range r.sources(o, refs, mirror) {
		r.look(source)
	}
	if len(r.losses) == 0 || c.scratch(c.remote(o)) {
		return nil
	}
	return r.loss()
}

// scratch reports a remote that is only in temporary folders.
func (c call) scratch(remote string) bool {
	urls, err := c.git("", "remote", "get-url", "--push", "--all", remote)
	if err != nil {
		urls = remote // a URL in place of a name
	}
	return !slices.ContainsFunc(strings.Split(urls, "\n"), func(url string) bool {
		path := strings.TrimPrefix(url, "file://")
		return !filepath.IsAbs(path) || !temporary(path)
	})
}

// removal gathers what the commits of a push take away.
type removal struct {
	call
	until  time.Time
	blobs  map[string][]hcl.Block // what was read before
	losses []hcl.Loss
	seen   map[hcl.Key]bool
	commit string // one that did it
}

func (r *removal) git(input, command string, args ...string) (string, error) {
	if r.limit = time.Until(r.until); r.limit <= 0 {
		return "", errors.New("no time left")
	}
	return r.call.git(input, command, args...)
}

// sources are the commits a push sends, by the names it was given.
func (r *removal) sources(o parsed, refs []string, mirror bool) (sources []string) {
	local := func(pattern string) []string {
		out, _ := r.git("", "for-each-ref", "--format=%(refname)", "--sort=-committerdate", "--count=20", pattern)
		return strings.Fields(out)
	}
	switch {
	case mirror || o.has("--all") || o.has("--branches"):
		return local("refs/heads")
	case len(refs) > 0:
	case o.has("--tags"): // and nothing else
		return nil
	default:
		return []string{"HEAD"}
	}
	for _, ref := range refs {
		from, to, two := strings.Cut(strings.TrimPrefix(ref, "+"), ":")
		switch {
		case strings.Contains(from, "*"):
			sources = append(sources, local(strings.TrimSuffix(from, "/*"))...)
		case from != "":
			sources = append(sources, from)
		case two && to == "": // the branches both sides have
			there := "refs/remotes/" + r.remote(o) + "/"
			known, _ := r.git("", "for-each-ref", "--format=%(refname)", there)
			sources = append(sources, slices.DeleteFunc(local("refs/heads"), func(branch string) bool {
				return !slices.Contains(strings.Fields(known), there+strings.TrimPrefix(branch, "refs/heads/"))
			})...)
		}
	}
	return sources
}

// look adds what the unpublished commits behind source take away: what a published commit
// they start from has, and source has not. So neither what a later commit puts back counts,
// nor what was never published. What a merge brings in from another published branch was
// taken away there: with more than one commit to start from, one of source's own must have
// done it.
func (r *removal) look(source string) {
	unpublished := func(args ...string) []string {
		out, _ := r.git("", "rev-list", args...)
		return strings.Split(out, "\n")
	}
	changes := []string{source, "--not", "--remotes", "--", ":(top)*.tf", ":(top)*.tofu"}
	if unpublished(append([]string{"--max-count=1"}, changes...)...)[0] == "" {
		return
	}
	tip, err := r.configuration(source)
	if err != nil {
		return
	}
	var lost []hcl.Loss
	known := func(l hcl.Loss) bool {
		return r.seen[l.Key] ||
			slices.ContainsFunc(lost, func(other hcl.Loss) bool { return other.Key == l.Key }) ||
			slices.ContainsFunc(strings.Split(os.Getenv("HOV_GUARD_REMOVE"), ":"), func(name string) bool { return hcl.Within(l.Name, strings.TrimSpace(name)) })
	}
	starts := 0
	for _, line := range unpublished("--boundary", source, "--not", "--remotes", "--") {
		commit, published := strings.CutPrefix(line, "-")
		if !published {
			continue
		}
		starts++
		was, err := r.configuration(commit)
		if err != nil {
			return
		}
		for _, l := range hcl.Losses(was, tip) {
			if !known(l) {
				lost = append(lost, l)
			}
		}
	}
	if len(lost) == 0 {
		return
	}
	by := map[hcl.Key]string{} // the commit that took an address, or the switch of one
	for _, line := range unpublished(append([]string{"--format=%H %P", "--max-count=" + strconv.Itoa(walked)}, changes...)...) {
		commit, parents, _ := strings.Cut(line, " ")
		if commit == "commit" || commit == "" {
			continue
		}
		after, err := r.configuration(commit)
		if err != nil {
			break
		}
		times := map[hcl.Key]int{}
		for _, parent := range strings.Fields(parents) {
			if before, err := r.configuration(parent); err == nil {
				for _, l := range hcl.Losses(before, after) {
					for _, key := range addresses(l) {
						times[key]++
					}
				}
			}
		}
		for key, n := range times { // what one parent of a merge lacks came in from there
			if n == len(strings.Fields(parents)) && by[key] == "" {
				by[key] = commit
			}
		}
	}
	for _, l := range lost {
		commit := ""
		for _, key := range addresses(l) {
			commit = cmp.Or(commit, by[key])
		}
		if commit != "" || starts == 1 {
			r.losses = append(r.losses, l)
			r.seen[l.Key] = true
			r.commit = cmp.Or(r.commit, commit)
		}
	}
}

func addresses(l hcl.Loss) (keys []hcl.Key) {
	if l.Protection != "" {
		return []hcl.Key{{Folder: l.Folder, Name: l.Name, Protection: "off"}}
	}
	for _, address := range l.Holds {
		keys = append(keys, hcl.Key{Folder: l.Folder, Name: address})
	}
	return keys
}

// configuration is the Terraform files of a commit.
func (r *removal) configuration(commit string) (hcl.Files, error) {
	tree, err := r.git("", "ls-tree", "-r", "-z", "--full-tree", commit)
	if err != nil {
		return nil, err
	}
	at := map[string][]string{} // the folders a blob is in
	var ask []string
	files := hcl.Files{}
	var run []string // folders with the file that terraform init writes
	for _, entry := range strings.Split(tree, "\x00") {
		meta, path, _ := strings.Cut(entry, "\t")
		fields := strings.Fields(meta)
		folder, name := ".", path
		if cut := strings.LastIndexByte(path, '/'); cut >= 0 {
			folder, name = path[:cut], path[cut+1:]
		}
		if name == ".terraform.lock.hcl" {
			run = append(run, folder)
		}
		if len(fields) != 3 || fields[1] != "blob" || !strings.HasSuffix(path, ".tf") && !strings.HasSuffix(path, ".tofu") {
			continue
		}
		if blocks, read := r.blobs[fields[2]]; read {
			files[folder] = append(files[folder], blocks...)
			continue
		}
		if at[fields[2]] == nil {
			ask = append(ask, fields[2])
		}
		at[fields[2]] = append(at[fields[2]], folder)
	}
	unread := func(blob string) {
		r.blobs[blob] = []hcl.Block{hcl.Unread}
		for _, folder := range at[blob] {
			files[folder] = append(files[folder], hcl.Unread)
		}
	}
	out := ""
	if len(ask) > 0 {
		out, err = r.git(strings.Join(ask, "\n"), "cat-file", "--batch")
	}
	// At a file that a partial clone does not have, git 2.43 stops and 2.56 says "missing".
	if err != nil {
		all, _ := r.git("", "rev-list", "--objects", "--no-walk", "--missing=print", commit, "--")
		lacks := map[string]bool{}
		for _, line := range strings.Split(all, "\n") {
			if object, missing := strings.CutPrefix(line, "?"); missing {
				lacks[object] = true
			}
		}
		ask = slices.DeleteFunc(ask, func(blob string) bool {
			if lacks[blob] {
				unread(blob)
			}
			return lacks[blob]
		})
		if out, err = "", nil; len(lacks) == 0 || len(ask) > 0 {
			out, err = r.git(strings.Join(ask, "\n"), "cat-file", "--batch")
		}
	}
	if err != nil {
		return nil, err
	}
	if len(out) > texts {
		return nil, fmt.Errorf("%d bytes of Terraform", len(out))
	}
	for len(out) > 0 {
		head, rest, _ := strings.Cut(out, "\n")
		fields := strings.Fields(head)
		if len(fields) == 2 && fields[1] == "missing" {
			unread(fields[0])
			out = rest
			continue
		}
		if len(fields) != 3 {
			return nil, fmt.Errorf("git cat-file said %q", head)
		}
		size, err := strconv.Atoi(fields[2])
		if err != nil || size > len(rest) {
			return nil, fmt.Errorf("git cat-file said %q", head)
		}
		r.blobs[fields[0]] = hcl.Parse(rest[:size])
		for _, folder := range at[fields[0]] {
			files[folder] = append(files[folder], r.blobs[fields[0]]...)
		}
		out = strings.TrimPrefix(rest[size:], "\n")
	}
	for _, folder := range run {
		if blocks, there := files[folder]; there {
			files[folder] = append(blocks, hcl.Run)
		}
	}
	return files, nil
}

// loss says what a push takes out of a configuration.
func (r *removal) loss() *loss {
	var gone, bare, names []string
	first, folder := "", r.losses[0].Folder
	for _, l := range r.losses {
		names = append(names, l.Name)
		where := l.Name
		if len(l.Holds) > 0 && l.Holds[0] != l.Name {
			var inside []string
			for _, address := range l.Holds {
				inside = append(inside, strings.TrimPrefix(address, l.Name+"."))
			}
			where += " (" + sample(inside) + ")"
		}
		if l.Folder != folder {
			where += " in " + l.Folder
		}
		if l.Protection != "" {
			bare = append(bare, l.Protection+" off "+where)
			continue
		}
		if gone = append(gone, where); first == "" {
			first = l.Name
		}
	}
	at := folder
	if at == "." {
		at = "the top folder"
	}
	var what []string
	if len(gone) > 0 {
		what = append(what, "It takes "+sample(gone)+" out of the Terraform configuration in "+at+
			". The next apply destroys what the configuration no longer names, also an apply that a pipeline or HCP Terraform runs, or a person approves.")
	}
	if len(bare) > 0 {
		what = append(what, "It takes "+sample(bare)+" in the Terraform configuration in "+at+": the switch that stops an apply before it destroys the thing.")
	}
	safe := "Leave the switch on. If the plan wants to replace the thing, find out which change asks for that."
	if first != "" {
		safe = "To deploy something else first, leave this in and apply with -target. If it only has a new name, add a `moved` block. To have Terraform let go of it and leave it running, put this in its place:\n" +
			"  removed {\n    from = " + first + "\n    lifecycle {\n      destroy = false\n    }\n  }"
	}
	if r.commit != "" {
		what[len(what)-1] += fmt.Sprintf(" (Commit %.12s.)", r.commit)
	}
	slices.Sort(names)
	return &loss{reason: "terraform", safe: safe,
		what: strings.Join(what, "\n"),
		way:  "If it is meant to go and nothing in it is needed, or its state was moved by hand, name it: HOV_GUARD_REMOVE=" + strings.Join(slices.Compact(names), ":") + " in front of the same command."}
}
