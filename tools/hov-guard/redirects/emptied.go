package main

import (
	"regexp"
	"slices"
	"strings"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// Programs other than rm and find that remove what a folder holds. The stand-in never
// sees them.

// rimraf judges the folders it is given as a recursive rm of them. One in a variable is
// left alone: it is nearly always a build folder.
func (d *decider) rimraf(run running) {
	rest, ok := startedBy(run.name, d.spelled(run), "rimraf")
	if !ok {
		return
	}
	var operands []word
	for _, a := range run.args[len(run.args)-len(rest):] {
		if !a.known || !strings.HasPrefix(a.text, "-") {
			operands = append(operands, a)
		}
	}
	placed, _ := place(run, operands, true)
	d.jobs = append(d.jobs, job{unchecked: true, run: func() {
		d.judge(run, placed, "rimraf removes these files itself, so nothing checks them when it runs.")
	}})
}

// Options of rsync whose value is the next word.
var rsyncValued = []string{"-e", "-f", "-B", "-T", "-M", "-@", "--rsh", "--rsync-path", "--exclude", "--include", "--exclude-from",
	"--include-from", "--files-from", "--filter", "--backup-dir", "--suffix", "--compare-dest", "--copy-dest", "--link-dest",
	"--temp-dir", "--partial-dir", "--log-file", "--log-file-format", "--out-format", "--max-size", "--min-size", "--max-alloc",
	"--bwlimit", "--timeout", "--contimeout", "--port", "--password-file", "--chmod", "--chown", "--usermap", "--groupmap",
	"--max-delete", "--modify-window", "--block-size", "--skip-compress", "--compress-choice", "--compress-level", "--zc", "--zl",
	"--checksum-choice", "--cc", "--checksum-seed", "--stop-after", "--stop-at", "--early-input", "--remote-option", "--info",
	"--debug", "--stderr", "--outbuf", "--iconv", "--address", "--sockopts", "--protocol", "--write-batch", "--only-write-batch",
	"--read-batch"}

// A pattern that names a checkout's history, and not only a .gitignore or a .github
// folder.
var gitHistory = regexp.MustCompile(`\.git(?:[^a-z]|$)`)

// The same, for a checkout further down than the top of the copy: /.git names only the
// one at the top.
var deepHistory = regexp.MustCompile(`(?m)(?:^|[\s_*]|[^\s_]/)\.git(?:[^a-z]|$)`)

// The filter rules that keep what they name from being deleted. Any other rule that
// names it (hide, risk, include, an exclude for the sending side alone) does not.
var (
	excludes = regexp.MustCompile(`^(?:-|exclude\b)[^s _]*[ _]`)
	protects = regexp.MustCompile(`^(?:P|protect\b)[^ _]*[ _]`)
)

// remote reports a place rsync reaches over the network: host:path, host::module or
// rsync://host.
func remote(place string) bool {
	before, _, colon := strings.Cut(place, ":")
	return colon && !strings.Contains(before, "/")
}

// there gives the path of a remote source on the other side. On an rsync server it
// starts below the module, whose name is no part of what is written.
func there(source string) string {
	host, path, _ := strings.Cut(source, ":")
	server := strings.HasPrefix(path, ":")
	if host == "rsync" && strings.HasPrefix(path, "//") {
		server = true
		_, path, _ = strings.Cut(path[2:], "/")
	}
	if server {
		_, path, _ = strings.Cut(path, "/")
	}
	return path
}

// mirror is an rsync call as far as it says what is deleted.
type mirror struct {
	deletes   bool     // it deletes from the destination, and is not only tried out
	kept      []string // what it leaves out
	protected []string // what it never deletes
	vcs       bool     // it leaves out what version control keeps for itself
	excluded  bool     // it deletes what it leaves out as well
	lists     []string // files that say what it leaves out
	relative  bool     // it writes each source under its whole path
	operands  []int
}

// filter takes in one filter rule.
func (m *mirror) filter(rule string) {
	if excludes.MatchString(rule) {
		m.kept = append(m.kept, rule)
	}
	if protects.MatchString(rule) {
		m.protected = append(m.protected, rule)
	}
}

// keepsHistory reports that the call leaves the .git of a checkout alone, which is its
// destination (top) or a folder in that. A list nobody can read counts as one that does:
// rsync stops at a missing one.
func (m mirror) keepsHistory(cwd string, top bool) bool {
	names := deepHistory
	if top {
		names = gitHistory
	}
	if slices.ContainsFunc(m.protected, names.MatchString) || m.excluded {
		return slices.ContainsFunc(m.protected, names.MatchString)
	}
	return m.vcs || slices.ContainsFunc(m.kept, names.MatchString) || slices.ContainsFunc(m.lists, func(list string) bool {
		if !filepath.IsAbs(list) {
			if cwd == "" {
				return true
			}
			list = filepath.Join(cwd, list)
		}
		if info, err := os.Stat(list); err != nil || !info.Mode().IsRegular() || info.Size() > 1<<20 {
			return true
		}
		patterns, err := os.ReadFile(list)
		return err != nil || names.Match(patterns)
	})
}

func readMirror(args []string) mirror {
	var m mirror
	for i := 0; i < len(args); i++ {
		text := args[i]
		if text == "--" {
			for i++; i < len(args); i++ {
				m.operands = append(m.operands, i)
			}
			break
		}
		if len(text) < 2 || text[0] != '-' {
			m.operands = append(m.operands, i)
			continue
		}
		name, value, attached := strings.Cut(text, "=")
		if !attached && slices.Contains(rsyncValued, name) && i+1 < len(args) {
			i++
			value = args[i]
		}
		if strings.HasPrefix(name, "--") {
			switch {
			case name == "--dry-run" || name == "--list-only" || name == "--help":
				return mirror{}
			case name == "--del" || (strings.HasPrefix(name, "--delete") && name != "--delete-missing-args"):
				m.deletes = true
				m.excluded = m.excluded || name == "--delete-excluded"
			case name == "--relative" || name == "--no-relative" || name == "--no-R":
				m.relative = name == "--relative"
			case name == "--cvs-exclude":
				m.vcs = true
			case name == "--exclude-from":
				m.lists = append(m.lists, value)
			case name == "--exclude":
				m.kept = append(m.kept, value)
			case name == "--filter":
				m.filter(value)
			}
			continue
		}
		// The letters of a cluster end at the first one that takes a value.
		for k, letter := range text[1:] {
			if letter == 'n' {
				return mirror{}
			}
			m.vcs = m.vcs || letter == 'C'
			m.relative = m.relative || letter == 'R'
			if strings.ContainsRune("efBTM@", letter) {
				value += text[k+2:]
				// `-ae ssh`: the value is the next word.
				if value == "" && i+1 < len(args) {
					i++
					value = args[i]
				}
				if letter == 'f' {
					m.filter(value)
				}
				break
			}
		}
	}
	return m
}

// rsync judges a mirror (--delete) into a folder on this machine: it removes from there
// everything the source does not hold.
func (d *decider) rsync(run running) {
	spelled := d.spelled(run)
	m := readMirror(spelled)
	if !m.deletes || len(m.operands) < 2 {
		return
	}
	last := m.operands[len(m.operands)-1]
	if remote(spelled[last]) {
		var from []string
		for _, i := range m.operands[:len(m.operands)-1] {
			if remote(spelled[i]) || !strings.HasSuffix(spelled[i], "/") {
				return
			}
			from = append(from, spelled[i])
		}
		d.mirrored(run, "rsync --delete", from, spelled[last])
		return
	}
	into, unknown := place(run, []word{run.args[last]}, true)
	if len(into) != 1 || unknown > 0 {
		return
	}
	// `src/` mirrors into the destination itself, and `src` into a folder of that name
	// inside it. With -R it is the folder of the whole path, or of what follows `/./` in it.
	var emptied, from []string
	for _, i := range m.operands[:len(m.operands)-1] {
		source := spelled[i]
		var local []string
		if remote(source) {
			source = there(source)
		} else {
			local, _ = place(run, []word{run.args[i]}, true)
			from = append(from, local...)
		}
		if m.relative {
			if _, after, marked := strings.Cut(source, "/./"); marked {
				source = after
			}
			unread := func() bool { return strings.ContainsRune(source, elsewhere) || strings.HasPrefix(source, "~") }
			if unread() && len(local) == 1 {
				source = local[0]
			}
			switch {
			case run.args[i].all:
				for _, path := range local {
					emptied = append(emptied, filepath.Join(into[0], filepath.Join("/", source, "..", filepath.Base(path))))
				}
			case unread():
				// An empty variable is the root, and that is written into the destination itself.
				emptied = append(emptied, into[0])
			default:
				emptied = append(emptied, filepath.Join(into[0], filepath.Join("/", source)))
			}
			continue
		}
		switch base := filepath.Base(source); {
		case run.args[i].all:
			for _, path := range local {
				emptied = append(emptied, filepath.Join(into[0], filepath.Base(path)))
			}
		case strings.HasSuffix(source, "/") || base == "." || base == "..":
			emptied = append(emptied, into[0])
		case !strings.ContainsRune(source, elsewhere):
			emptied = append(emptied, filepath.Join(into[0], base))
		}
	}
	for i, path := range emptied {
		if real, err := filepath.EvalSymlinks(path); err == nil {
			emptied[i] = real
		}
	}
	if len(emptied) == 0 {
		return
	}
	d.jobs = append(d.jobs, job{unchecked: true, run: func() {
		v := d.removal(run.cwd, emptied, strings.Join(d.purpose, string(filepath.ListSeparator)))
		d.cleared = append(d.cleared, v.Cleared...)
		// A mirror is mostly there to put a copy where the backup does not reach.
		if v.Reason == "" || v.All || v.Reason == keep.Unsearched || v.Reason == keep.Outside {
			return
		}
		lines := []string{refused, "`rsync --delete` removes everything in its destination that the source does not hold."}
		if v.Reason == keep.Checkout || v.Reason == keep.Worktree {
			top, _ := filepath.EvalSymlinks(into[0])
			if m.keepsHistory(run.cwd, v.Path == top) {
				return
			}
			lines = append(lines, "To keep the checkout's own history, add `--filter='P .git'`.")
		}
		// Keeping a second copy of the same kind of folder is what a mirror is for.
		if !v.Fixed && len(from) > 0 && d.removal(run.cwd, from, "").Reason == v.Reason {
			return
		}
		d.explained(v, lines)
	}})
}
