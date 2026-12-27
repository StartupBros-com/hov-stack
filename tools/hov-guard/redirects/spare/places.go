package spare

import (
	"regexp"
	"slices"
	"strings"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

// spots are the places that the words of a command lead to, from the folders it works in.
type spots struct {
	in    []string        // those folders: not the one it starts in when it goes on at once
	lost  bool            // it goes to one that nobody can tell from its text
	exact map[string]bool // whole paths
	paths [][]string      // whole paths with a pattern in them, in their parts
	ends  [][]string      // the last parts of a path that starts with something unknown
	bare  []string        // words that can be the name of a file anywhere
}

// The parts of a path that only the shell or another program can fill in.
const unfilled = "$`{}\\"

func parted(path string) []string { return strings.Split(path, "/") }

// spotsOf reads a command that starts in a folder.
func spotsOf(command, cwd string) *spots {
	command = filled(command)
	all := parts(command)
	s := &spots{lost: !filepath.IsAbs(cwd) || all == nil, exact: map[string]bool{}}
	real := func(dir string) string {
		if real, err := filepath.EvalSymlinks(dir); err == nil {
			return real
		}
		return dir
	}
	at, was, stack := real(cwd), "", []string(nil)
	works := func() {
		if !slices.Contains(s.in, at) {
			if len(s.in) == 8 {
				s.lost = true
				return
			}
			s.in = append(s.in, at)
		}
	}
	if strings.Contains(command, "(cd") || strings.Contains(command, "( cd") {
		works() // it comes back
	}
	for _, one := range all {
		if one.loose {
			continue
		}
		verb, to := one.words[0], ""
		switch given := arguments(one.call); {
		case verb == "popd":
			if len(stack) > 0 {
				to, stack = stack[len(stack)-1], stack[:len(stack)-1]
			}
		case verb != "cd" && verb != "pushd":
			works()
			continue
		case verb == "cd" && len(one.words) == 1:
			to = atHome("~")
		case len(given) < 2 || len(given) != len(one.words):
		case given[len(given)-1] == "-":
			to = was
		default:
			if to = atHome(given[len(given)-1]); !filepath.IsAbs(to) {
				to = filepath.Join(at, to)
			}
		}
		if !filepath.IsAbs(to) {
			s.lost = true
			continue
		}
		if verb == "pushd" {
			stack = append(stack, at)
		}
		at, was = real(to), at
	}
	if len(s.in) == 0 {
		works()
	}
	known := map[string]bool{}
	for _, word := range words(command) {
		if known[word] || strings.HasPrefix(word, "-") {
			continue
		}
		known[word] = true
		if !strings.Contains(word, "/") {
			s.bare = append(s.bare, word)
		}
		if at := strings.LastIndexAny(word, unfilled); at >= 0 {
			if slash := strings.Index(word[at:], "/"); slash >= 0 {
				s.end(word[at+slash+1:])
			}
			first := strings.LastIndex(word[:strings.IndexAny(word, unfilled)], "/")
			if first <= 0 {
				continue
			}
			word = word[:first] // the folder before what is unknown
		}
		if filepath.IsAbs(word) {
			word = filepath.Clean(word)
			top, _, _ := strings.Cut(word[1:], "/")
			if _, err := os.Lstat("/" + top); err != nil { // in code: folder + "/name"
				s.end(word[1:])
				continue
			}
			s.path(filepath.Join(real(filepath.Dir(word)), filepath.Base(word)))
			continue
		}
		if s.lost {
			s.end(word)
		}
		for _, dir := range s.in {
			if filepath.IsAbs(dir) {
				s.path(filepath.Join(dir, word))
			}
		}
	}
	return s
}

// inside reports whether a git in the command is one of this checkout.
func (s *spots) inside(top string) bool {
	return s.over(top) || s.exact[top] ||
		slices.ContainsFunc(s.in, func(dir string) bool { return strings.HasPrefix(dir+"/", top+"/") })
}

// over reports whether the command goes to a folder that the path is in.
func (s *spots) over(path string) bool {
	return slices.ContainsFunc(s.in, func(dir string) bool { return strings.HasPrefix(path, strings.TrimSuffix(dir, "/")+"/") })
}

func (s *spots) path(path string) {
	if strings.ContainsAny(path, "*?[") {
		s.paths = append(s.paths, parted(path))
	}
	s.exact[path] = true // which a name with such a sign in it can be too
}

func (s *spots) end(tail string) {
	if tail = filepath.Clean(tail); tail != "." && !strings.HasPrefix(tail, "..") {
		s.ends = append(s.ends, parted(tail))
	}
}

// has tells how the command names a file of a checkout: by its own name, or by one of the
// folders it is in, the checkout itself only when whole is set. A pattern that says no more than
// an ending stands for its folder.
func (s *spots) has(top, path string, whole, own bool) (file, folder bool) {
	full, from := parted(filepath.Join(top, path)), len(parted(top))
	if whole {
		from--
	}
	fit := func(name, with string) bool {
		if name == with || !strings.ContainsAny(name, "*?[") {
			return name == with
		}
		ok, _ := filepath.Match(name, with)
		return ok
	}
	along := func(names, with []string) bool {
		return len(names) <= len(with) && slices.EqualFunc(names, with[:len(names)], fit)
	}
	note := func(names []string, end int) {
		if end == len(full) && !vague(names[len(names)-1]) {
			file = true
		} else if end > from && !(end == from+1 && vague(names[len(names)-1])) {
			folder = true
		}
	}
	for end := from + 1; end <= len(full); end++ {
		if s.exact[strings.Join(full[:end], "/")] {
			file, folder = file || end == len(full), folder || end < len(full)
		}
	}
	for _, names := range s.paths {
		if along(names, full) {
			note(names, len(names))
		}
	}
	if s.lost && !whole && !own { // the rest could be about a folder anywhere
		return file, folder
	}
	for _, names := range s.ends {
		for at := from; at+len(names) <= len(full); at++ {
			if along(names, full[at:]) {
				note(names, at+len(names))
			}
		}
	}
	if !file {
		inside := s.lost || folder || slices.ContainsFunc(s.in, func(dir string) bool { return along(parted(dir), full) })
		file = inside && slices.ContainsFunc(s.bare, func(word string) bool {
			return names(word, full[len(full)-1]) || !vague(word) && fit(word, full[len(full)-1])
		})
	}
	return file, folder
}

// vague is a pattern that says no more than an ending: *.md, not draft-*.md.
func vague(name string) bool {
	return strings.ContainsAny(name, "*?[") && len(strings.Trim(strings.TrimSuffix(name, filepath.Ext(name)), "*?[].")) < 2
}

var (
	assigned = regexp.MustCompile(`(?:^|[\s;&|({])([A-Za-z_][A-Za-z0-9_]*)=(?:"([^"\s]*)"|'([^'\s]*)'|([^\s'"` + "`" + `;&|<>()]*))(?:[\s;&|)]|$)`)
	variable = regexp.MustCompile(`\$(?:([A-Za-z_][A-Za-z0-9_]*)|\{([A-Za-z_][A-Za-z0-9_]*)(?::?\?[^{}]*)?\})`)
)

// filled writes out the variables to which the command itself gives one plain value.
func filled(command string) string {
	if !strings.Contains(command, "$") {
		return command
	}
	values := map[string]string{}
	for rest := command; ; {
		at := assigned.FindStringSubmatchIndex(rest)
		if at == nil {
			break
		}
		name, value := rest[at[2]:at[3]], ""
		for _, group := range []int{4, 6, 8} {
			if at[group] >= 0 {
				value = rest[at[group]:at[group+1]]
			}
		}
		if was, twice := values[name]; twice && was != value {
			value = "$" + name
		}
		values[name] = value
		rest = rest[at[3]+1:]
	}
	for range 3 {
		if len(command) > 64<<10 {
			break
		}
		command = variable.ReplaceAllStringFunc(command, func(text string) string {
			name := variable.FindStringSubmatch(text)
			if value, ok := values[name[1]+name[2]]; ok {
				return value
			}
			return text
		})
	}
	return command
}
