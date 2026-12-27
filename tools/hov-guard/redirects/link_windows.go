package main

import (
	"fmt"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

// exe is what the name of a program ends in.
const exe = ".exe"

// link gives this program another name: a second name of the same file, because a link that
// leads to one takes rights most accounts do not have here. One that is running keeps its
// file, but can be moved out of the way.
func link(self, name string) error {
	if isThisProgram(name) {
		return nil
	}
	staged := fmt.Sprintf("%s.%d", name, os.Getpid())
	if err := os.Link(self, staged); err != nil {
		program, err := os.ReadFile(self)
		if err != nil {
			return err
		}
		if err := os.WriteFile(staged, program, 0o700); err != nil {
			return err
		}
	}
	os.Rename(name, staged+".old")
	err := os.Rename(staged, name)
	os.Remove(staged + ".old")
	return err
}
