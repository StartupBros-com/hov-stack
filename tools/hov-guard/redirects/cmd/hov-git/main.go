// hov-git is the stand-in for git as a program of its own: see package git.
package main

import (
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/git"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

func main() { git.Main(os.Args[1:]) }
