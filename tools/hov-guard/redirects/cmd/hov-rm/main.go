//go:build unix

// hov-rm is the stand-in for rm as a program of its own: see package rm.
package main

import (
	"os"
	"path/filepath"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/rm"
)

func main() { rm.Main(filepath.Base(os.Args[0]), os.Args[1:]) }
