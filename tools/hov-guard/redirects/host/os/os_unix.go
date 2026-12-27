//go:build unix

// Package os is what this program uses of Go's own, under the names Unix gives files. Here
// that is Go's own. On Windows it takes and gives the names Git Bash uses, /c/Users/me for
// C:\Users\me, because that is how an agent writes them there, and because every rule of
// this program is about such names.
package os

import (
	"os"
	"time"
)

type (
	DirEntry = os.DirEntry
	File     = os.File
	FileInfo = os.FileInfo
	FileMode = os.FileMode
	Signal   = os.Signal
)

const (
	ModeCharDevice = os.ModeCharDevice
	ModeDevice     = os.ModeDevice
	ModeSymlink    = os.ModeSymlink
	O_APPEND       = os.O_APPEND
	O_CREATE       = os.O_CREATE
	O_EXCL         = os.O_EXCL
	O_RDONLY       = os.O_RDONLY
	O_RDWR         = os.O_RDWR
	O_WRONLY       = os.O_WRONLY
)

var (
	Args   = os.Args
	Stdin  = os.Stdin
	Stdout = os.Stdout
	Stderr = os.Stderr
)

func Environ() []string                         { return os.Environ() }
func Executable() (string, error)               { return os.Executable() }
func Exit(code int)                             { os.Exit(code) }
func Getenv(name string) string                 { return os.Getenv(name) }
func Getpid() int                               { return os.Getpid() }
func Getwd() (string, error)                    { return os.Getwd() }
func IsNotExist(err error) bool                 { return os.IsNotExist(err) }
func Lstat(name string) (FileInfo, error)       { return os.Lstat(name) }
func MkdirAll(name string, mode FileMode) error { return os.MkdirAll(name, mode) }
func Open(name string) (*File, error)           { return os.Open(name) }
func OpenFile(name string, flag int, mode FileMode) (*File, error) {
	return os.OpenFile(name, flag, mode)
}
func ReadDir(name string) ([]DirEntry, error) { return os.ReadDir(name) }
func ReadFile(name string) ([]byte, error)    { return os.ReadFile(name) }
func Readlink(name string) (string, error)    { return os.Readlink(name) }
func Remove(name string) error                { return os.Remove(name) }
func RemoveAll(name string) error             { return os.RemoveAll(name) }
func Rename(from, to string) error            { return os.Rename(from, to) }
func SameFile(a, b FileInfo) bool             { return os.SameFile(a, b) }
func Setenv(name, value string) error         { return os.Setenv(name, value) }
func Stat(name string) (FileInfo, error)      { return os.Stat(name) }
func UserHomeDir() (string, error)            { return os.UserHomeDir() }
func WriteFile(name string, data []byte, mode FileMode) error {
	return os.WriteFile(name, data, mode)
}

// Handed gives arguments, or an environment, the form a program that is not of Git Bash needs.
func Handed(words []string) []string { return words }

// Native is the name a program that is not of Git Bash needs for a file.
func Native(name string) string { return name }

func Chmod(name string, mode FileMode) error             { return os.Chmod(name, mode) }
func Chtimes(name string, used, written time.Time) error { return os.Chtimes(name, used, written) }
func CreateTemp(dir, pattern string) (*File, error)      { return os.CreateTemp(dir, pattern) }
func Link(from, to string) error                         { return os.Link(from, to) }
func Mkdir(name string, mode FileMode) error             { return os.Mkdir(name, mode) }
func MkdirTemp(dir, pattern string) (string, error)      { return os.MkdirTemp(dir, pattern) }
func Symlink(to, name string) error                      { return os.Symlink(to, name) }
