// Package host turns the names Git Bash gives files on Windows into the ones Windows knows,
// and back. Git Bash sees drive C as /c, the folder Git is installed in as /, and the
// person's temporary folder as /tmp.
package host

import (
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"syscall"
)

// Windows reports the system itself, and not WSL on it.
const Windows = true

// Drives is where the drives of Windows are, as Git Bash has them.
const Drives = "/"

var (
	onDrive = regexp.MustCompile(`^(?:/([A-Za-z])|([A-Za-z]):)(/|$)`)
	// Other names of a drive: //localhost/c$, //?/C:, and the one Git Bash has in /proc.
	aliased = regexp.MustCompile(`(?i)^(?://(?:localhost|127\.0\.0\.1|[.?])/([a-z])[$:]|/proc/cygdrive/([a-z]))(/|$)`)
	short   = regexp.MustCompile(`~\d`)
	disk    = regexp.MustCompile(`^/dev/sd[a-z]+\d*$`)
)

// Disk reports the name Git Bash has for a disk or a part of one. It shows no file for it.
func Disk(name string) bool { return disk.MatchString(path.Clean(name)) }

// Unix gives a name the form Git Bash has for it: C:\Users\me and C:/Users/me are
// /c/Users/me, and so is /c/USERS~1/me. A name that starts nowhere only gets its slashes turned.
func Unix(name string) string {
	name = aliased.ReplaceAllString(strings.ReplaceAll(name, `\`, "/"), "/$1$2$3")
	if m := onDrive.FindStringSubmatch(name); m != nil {
		name = "/" + strings.ToLower(m[1]+m[2]) + name[2:]
		if short.MatchString(name) {
			name = long(name[:2], name[2:])
		}
		if git := unrooted(gitRoot()); len(name) >= len(git) && strings.EqualFold(name[:len(git)], git) && (len(name) == len(git) || name[len(git)] == '/') {
			name = "/" + strings.TrimPrefix(name[len(git):], "/")
		}
	}
	return name
}

// long writes out the short names (PROGRA~1) in a path on a drive, as far as it exists.
func long(drive, rest string) string {
	buf := make([]uint16, 1<<15)
	for end := len(rest); end > 1; end = strings.LastIndexByte(rest[:end], '/') {
		from, err := syscall.UTF16PtrFromString(drive[1:] + ":" + filepath.FromSlash(rest[:end]))
		if err != nil {
			break
		}
		if n, err := syscall.GetLongPathName(from, &buf[0], uint32(len(buf))); err == nil && n > 0 && int(n) < len(buf) {
			return drive + filepath.ToSlash(syscall.UTF16ToString(buf[:n])[2:]) + rest[end:]
		}
	}
	return drive + rest
}

func unrooted(name string) string {
	return "/" + strings.ToLower(name[:1]) + strings.ReplaceAll(name[2:], `\`, "/")
}

// Native gives a name the form that Windows and its programs have for it.
func Native(name string) string {
	name = Unix(name)
	if !strings.HasPrefix(name, "/") || strings.HasPrefix(name, "//") {
		return filepath.FromSlash(name)
	}
	name = path.Clean(name)
	if m := onDrive.FindStringSubmatch(name); m != nil {
		return strings.ToUpper(m[1]) + `:\` + filepath.FromSlash(strings.TrimPrefix(name[2:], "/"))
	}
	if name == "/dev/null" {
		return "NUL"
	}
	if name == "/tmp" || strings.HasPrefix(name, "/tmp/") {
		return temporary() + filepath.FromSlash(name[len("/tmp"):])
	}
	return gitRoot() + filepath.FromSlash(name)
}

// gitRoot is the folder Git for Windows is installed in, from where its bash is.
var gitRoot = sync.OnceValue(func() string {
	for _, tool := range []string{"cygpath.exe", "git.exe"} {
		found, err := exec.LookPath(tool)
		if err != nil {
			continue
		}
		for dir := filepath.Dir(found); len(dir) > 3; dir = filepath.Dir(dir) {
			if info, err := os.Stat(filepath.Join(dir, `usr\bin\bash.exe`)); err == nil && info.Mode().IsRegular() {
				return dir
			}
		}
	}
	return `C:\Program Files\Git`
})

// Shell is Git Bash. Windows has a bash.exe of its own that starts Linux.
func Shell() string { return filepath.Join(gitRoot(), `usr\bin\bash.exe`) }

// temporary is the folder for temporary files. One that is set to another kind of folder is
// not believed, because everything in it counts as scratch.
func temporary() string {
	if dir := os.TempDir(); strings.EqualFold(filepath.Base(dir), "temp") || strings.EqualFold(filepath.Base(dir), "tmp") {
		return dir
	}
	return filepath.Join(os.Getenv("LOCALAPPDATA"), "Temp")
}
