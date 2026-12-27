// Package os is what this program uses of Go's own, under the names Git Bash gives files:
// see os_unix.go.
package os

import (
	"os"
	"regexp"
	"strings"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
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

func Environ() []string { return os.Environ() }

func Executable() (string, error) {
	name, err := os.Executable()
	return host.Unix(name), err
}

func Exit(code int) { os.Exit(code) }

// Getenv gives a variable that names one file the name Git Bash has for it. HOME is not
// always set outside of Git Bash.
func Getenv(name string) string {
	value := os.Getenv(name)
	if value == "" && name == "HOME" {
		value = os.Getenv("USERPROFILE")
	}
	if len(value) > 2 && value[1] == ':' && (value[2] == '\\' || value[2] == '/') && !strings.Contains(value, ";") {
		value = host.Unix(value)
	}
	return value
}

func Getpid() int { return os.Getpid() }

func Getwd() (string, error) {
	name, err := os.Getwd()
	return host.Unix(name), err
}

func IsNotExist(err error) bool                 { return os.IsNotExist(err) }
func Lstat(name string) (FileInfo, error)       { return os.Lstat(host.Native(name)) }
func MkdirAll(name string, mode FileMode) error { return os.MkdirAll(host.Native(name), mode) }
func Open(name string) (*File, error)           { return os.Open(host.Native(name)) }

func OpenFile(name string, flag int, mode FileMode) (*File, error) {
	return os.OpenFile(host.Native(name), flag, mode)
}

func ReadDir(name string) ([]DirEntry, error) { return os.ReadDir(host.Native(name)) }
func ReadFile(name string) ([]byte, error)    { return os.ReadFile(host.Native(name)) }

func Readlink(name string) (string, error) {
	to, err := os.Readlink(host.Native(name))
	return host.Unix(to), err
}

func Remove(name string) error           { return os.Remove(host.Native(name)) }
func RemoveAll(name string) error        { return os.RemoveAll(host.Native(name)) }
func Rename(from, to string) error       { return os.Rename(host.Native(from), host.Native(to)) }
func SameFile(a, b FileInfo) bool        { return os.SameFile(a, b) }
func Setenv(name, value string) error    { return os.Setenv(name, value) }
func Stat(name string) (FileInfo, error) { return os.Stat(host.Native(name)) }

// UserHomeDir is what ~ stands for in Git Bash.
func UserHomeDir() (string, error) {
	if home := Getenv("HOME"); home != "" {
		return home, nil
	}
	name, err := os.UserHomeDir()
	return host.Unix(name), err
}

func WriteFile(name string, data []byte, mode FileMode) error {
	return os.WriteFile(host.Native(name), data, mode)
}

var handed = regexp.MustCompile(`^(-[^=/]*=|[A-Za-z_]+=|)/([a-z])(/|$)`)

// Handed gives arguments, or an environment, the form a program that is not of Git Bash needs:
// --git-dir=/c/a is --git-dir=C:/a. Git Bash does the same for the ones it starts.
func Handed(words []string) []string {
	out := make([]string, len(words))
	for i, word := range words {
		out[i] = handed.ReplaceAllString(word, "${1}${2}:/")
	}
	return out
}

// Native is the name a program that is not of Git Bash needs for a file.
func Native(name string) string { return host.Native(name) }

func Chmod(name string, mode FileMode) error { return os.Chmod(host.Native(name), mode) }
func Chtimes(name string, used, written time.Time) error {
	return os.Chtimes(host.Native(name), used, written)
}
func CreateTemp(dir, pattern string) (*File, error) { return os.CreateTemp(host.Native(dir), pattern) }
func Link(from, to string) error                    { return os.Link(host.Native(from), host.Native(to)) }
func Mkdir(name string, mode FileMode) error        { return os.Mkdir(host.Native(name), mode) }
func MkdirTemp(dir, pattern string) (string, error) {
	if dir != "" {
		dir = host.Native(dir)
	}
	name, err := os.MkdirTemp(dir, pattern)
	return host.Unix(name), err
}
func Symlink(to, name string) error { return os.Symlink(host.Native(to), host.Native(name)) }
