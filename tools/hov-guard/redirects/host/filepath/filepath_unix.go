//go:build unix

// Package filepath is what this program uses of Go's own, under the names Unix gives files:
// see package host/os.
package filepath

import (
	"io/fs"
	"path/filepath"
)

const ListSeparator = filepath.ListSeparator

func Base(path string) string                  { return filepath.Base(path) }
func Clean(path string) string                 { return filepath.Clean(path) }
func Dir(path string) string                   { return filepath.Dir(path) }
func EvalSymlinks(path string) (string, error) { return filepath.EvalSymlinks(path) }
func Ext(path string) string                   { return filepath.Ext(path) }

// FromShell gives a file that is named in a command the name it has here.
func FromShell(name string) string { return name }

// Spelled gives a command with the files in it named as they are here.
func Spelled(command string) string { return command }

func Glob(pattern string) ([]string, error)        { return filepath.Glob(pattern) }
func IsAbs(path string) bool                       { return filepath.IsAbs(path) }
func Join(parts ...string) string                  { return filepath.Join(parts...) }
func Match(pattern, name string) (bool, error)     { return filepath.Match(pattern, name) }
func Split(path string) (dir, file string)         { return filepath.Split(path) }
func SplitList(list string) []string               { return filepath.SplitList(list) }
func WalkDir(root string, fn fs.WalkDirFunc) error { return filepath.WalkDir(root, fn) }

func Abs(path string) (string, error)       { return filepath.Abs(path) }
func Rel(base, path string) (string, error) { return filepath.Rel(base, path) }
