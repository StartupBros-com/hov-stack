//go:build unix

// Package host turns the names Git Bash gives files on Windows into the ones Windows knows,
// and back. Elsewhere a file has one name.
package host

// Windows reports the system itself, and not WSL on it.
const Windows = false

// Drives is where the drives of Windows are, as WSL has them.
const Drives = "/mnt/"

// Disk reports the name of a whole disk that this system shows no file for.
func Disk(string) bool { return false }

// Shell is the program that runs a line of Bash.
func Shell() string { return "bash" }
