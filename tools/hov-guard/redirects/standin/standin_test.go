//go:build unix

package standin

import (
	"os"
	"path/filepath"
	"testing"
)

func TestFindTakesOnlyWhatComesAfterItself(t *testing.T) {
	root := t.TempDir()
	dirs := map[string]string{}
	for _, name := range []string{"before", "own", "empty", "after", "last"} {
		dirs[name] = filepath.Join(root, name)
		if err := os.Mkdir(dirs[name], 0o755); err != nil {
			t.Fatal(err)
		}
		if name == "empty" {
			continue
		}
		if err := os.WriteFile(dirs[name]+"/rm", []byte("#!/bin/sh\n"), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	self, err := os.Stat(dirs["own"] + "/rm")
	if err != nil {
		t.Fatal(err)
	}
	list := func(names ...string) (out []string) {
		for _, name := range names {
			out = append(out, dirs[name])
		}
		return out
	}
	for _, c := range []struct {
		path []string
		want string
	}{
		{list("before", "own", "empty", "after", "last"), "after"},
		{list("own", "last"), "last"},
		{list("before", "own"), ""},         // nothing after itself: the caller falls back to the system's rm
		{list("before", "after"), "before"}, // run by full path, not on PATH
	} {
		want := ""
		if c.want != "" {
			want = dirs[c.want] + "/rm"
		}
		if got := find("rm", c.path, self); got != want {
			t.Errorf("find(%v) = %q, want %q", c.path, got, want)
		}
	}
}
