//go:build unix

package main

import (
	"fmt"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

// exe is what the name of a program ends in.
const exe = ""

// link points a name at this program, in one step: a shell of the same session may be
// looking the name up.
func link(self, name string) error {
	if to, err := os.Readlink(name); err == nil && to == self {
		return nil
	}
	staged := fmt.Sprintf("%s.%d", name, os.Getpid())
	if err := os.Symlink(self, staged); err != nil {
		return err
	}
	return os.Rename(staged, name)
}
