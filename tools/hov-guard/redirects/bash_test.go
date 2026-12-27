//go:build linux

package main

import (
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"os/exec"
	"slices"
	"strings"
	"testing"
)

// Only these fixed, disposable fixtures go to Bash, never analysis input.
func TestSuccessfulFilterCanEraseItsInput(t *testing.T) {
	const data = "b\na\nb\n"
	for _, tc := range []struct {
		cmd, wantInput string
	}{
		{`sort -u ledger > ledger`, ""},
		{`tr a b < ledger > ./ledger`, ""},
		{`sort -u "$src" > "${src}"`, ""},
		{`sort -u "$src" > "${src}.out"`, data},
	} {
		dir := t.TempDir()
		input := filepath.Join(dir, "ledger")
		if err := os.WriteFile(input, []byte(data), 0600); err != nil {
			t.Fatal(err)
		}
		bash := exec.Command("/bin/bash", "--noprofile", "--norc", "-s")
		bash.Dir, bash.Env = dir, []string{"src=ledger", "LC_ALL=C", "PATH=/usr/bin:/bin"}
		bash.Stdin = strings.NewReader(tc.cmd)
		if log, err := bash.CombinedOutput(); err != nil {
			t.Fatalf("%q: %v: %s", tc.cmd, err, log)
		}
		got, err := os.ReadFile(input)
		if err != nil || string(got) != tc.wantInput {
			t.Fatalf("%q: input after success: %q, %v", tc.cmd, got, err)
		}
		if tc.wantInput == data {
			if out, err := os.ReadFile(input + ".out"); err != nil || string(out) != "a\nb\n" {
				t.Fatalf("%q: output: %q, %v", tc.cmd, out, err)
			}
		}
		if flagged := slices.Contains(assess(tc.cmd).Loss, "input_truncated"); flagged != (len(got) == 0) {
			t.Errorf("%q: flagged=%v, %d bytes remain", tc.cmd, flagged, len(got))
		}
	}
}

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
