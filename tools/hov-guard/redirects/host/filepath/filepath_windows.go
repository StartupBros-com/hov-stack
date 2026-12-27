// Package filepath is what this program uses of Go's own, under the names Git Bash gives
// files: see package host/os.
package filepath

import (
	"io/fs"
	"path"
	"path/filepath"
	"regexp"
	"slices"
	"strings"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
)

// ListSeparator is that of Windows: a colon is part of C:\Users.
const ListSeparator = filepath.ListSeparator

func Base(name string) string  { return path.Base(host.Unix(name)) }
func Clean(name string) string { return host.Unix(path.Clean(host.Unix(name))) }
func Dir(name string) string   { return path.Dir(host.Unix(name)) }
func Ext(name string) string   { return path.Ext(name) }
func IsAbs(name string) bool   { return strings.HasPrefix(host.Unix(name), "/") }

func EvalSymlinks(name string) (string, error) {
	real, err := filepath.EvalSymlinks(host.Native(name))
	if err != nil {
		return "", err
	}
	return host.Unix(real), nil
}

// FromShell gives a file that is named in a command the name it has here.
func FromShell(name string) string { return host.Unix(name) }

var driveLetter = regexp.MustCompile(`\b([A-Za-z]):[\\/]`)

// Spelled gives a command with the files in it named as they are here: C:\a is /c/a.
func Spelled(command string) string {
	return driveLetter.ReplaceAllStringFunc(command, func(at string) string { return "/" + strings.ToLower(at[:1]) + "/" })
}

func Glob(pattern string) ([]string, error) {
	found, err := filepath.Glob(host.Native(pattern))
	for i := range found {
		found[i] = host.Unix(found[i])
	}
	return found, err
}

func Join(parts ...string) string {
	parts = slices.DeleteFunc(slices.Clone(parts), func(part string) bool { return part == "" })
	for i, part := range parts {
		if i == 0 {
			parts[i] = host.Unix(part)
		} else {
			parts[i] = strings.ReplaceAll(part, `\`, "/")
		}
	}
	return host.Unix(path.Join(parts...))
}

func Match(pattern, name string) (bool, error) { return path.Match(pattern, name) }
func Split(name string) (dir, file string)     { return path.Split(host.Unix(name)) }

// SplitList takes a list that Windows made, with semicolons, and one that a shell made, with
// colons.
func SplitList(list string) (all []string) {
	for _, item := range strings.FieldsFunc(list, func(r rune) bool { return r == ';' }) {
		start := 0
		for i := range len(item) {
			if item[i] == ':' && (i-start != 1 || i+1 < len(item) && item[i+1] != '/' && item[i+1] != '\\') {
				all = append(all, item[start:i])
				start = i + 1
			}
		}
		all = append(all, item[start:])
	}
	return all
}

func WalkDir(root string, fn fs.WalkDirFunc) error {
	return filepath.WalkDir(host.Native(root), func(name string, entry fs.DirEntry, err error) error {
		return fn(host.Unix(name), entry, err)
	})
}

func Abs(name string) (string, error) {
	full, err := filepath.Abs(host.Native(name))
	return host.Unix(full), err
}

// Rel compares the names as they are: Go's own takes c:\Users and C:\users for one.
func Rel(base, name string) (string, error) {
	rel, err := filepath.Rel(host.Native(base), host.Native(name))
	return filepath.ToSlash(rel), err
}
