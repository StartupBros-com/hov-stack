//go:build linux

package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// Only these fixed, disposable fixtures go to Bash, never analysis input.
func TestSameSyntaxDifferentEffects(t *testing.T) {
	const cmd = `printf new > "$dest"`
	r := analyze(cmd)
	if len(r.Outputs) != 1 || r.Outputs[0].Target != "dynamic" || r.Outputs[0].Mode != "truncate" {
		t.Fatal(r)
	}
	for _, state := range []string{"absent", "existing", "link"} {
		t.Run(state, func(t *testing.T) {
			dir := t.TempDir()
			dest := filepath.Join(dir, "output")
			observed := dest
			if state == "link" {
				observed = filepath.Join(dir, "other")
				if err := os.Symlink("other", dest); err != nil {
					t.Fatal(err)
				}
			}
			if state != "absent" {
				if err := os.WriteFile(observed, []byte("original"), 0600); err != nil {
					t.Fatal(err)
				}
			}
			bash := exec.Command("/bin/bash", "--noprofile", "--norc", "-s")
			bash.Dir, bash.Env = dir, []string{"dest=output", "LC_ALL=C"}
			bash.Stdin = strings.NewReader(cmd)
			if log, err := bash.CombinedOutput(); err != nil {
				t.Fatalf("%v: %s", err, log)
			}
			got, err := os.ReadFile(observed)
			if err != nil || string(got) != "new" {
				t.Fatalf("got %q, %v", got, err)
			}
		})
	}
}
