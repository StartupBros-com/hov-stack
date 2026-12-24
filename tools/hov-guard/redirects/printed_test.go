package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// What a refusal prints is pasted as it stands. The line that copies and then deletes
// has to get past this check itself, and must delete nothing unless the copy worked.
func TestPrintedCopyLines(t *testing.T) {
	l := newLab(t)
	for _, c := range []struct{ typed, copier, deletes string }{
		{"docker volume rm shop", "docker", "docker volume rm shop"},
		{"docker compose down -v", "docker", "docker volume rm shop"},
		{"podman volume prune -f", "podman", "podman volume rm shop"},
		{"dropdb shop", "pg_dump", "dropdb shop"},
		{`mongosh shop --eval "db.dropDatabase()"`, "mongodump", `mongosh shop --eval db.dropDatabase()`},
	} {
		said := l.decider().decide(request{Command: c.typed, Cwd: l.root}).Message
		_, line, found := strings.Cut(said, "\nf=~/")
		if !found {
			t.Errorf("%s: no line to copy it first: %q", c.typed, said)
			continue
		}
		line, _, _ = strings.Cut(line, "\n")
		line = strings.NewReplacer("<name>", "shop", "mongosh ...", c.typed).Replace("f=~/" + line)
		if a := l.decider().decide(request{Command: line, Cwd: l.root}); a.Decision != "allow" {
			t.Errorf("%s: the line it prints is refused: %s\n%s", c.typed, line, a.Message)
		}
		for name, copying := range map[string]struct {
			does    string
			deletes bool
		}{
			"the copy works":         {"echo rows", true},
			"the copy fails":         {"echo half; exit 1", false},
			"the copy holds nothing": {":", false},
		} {
			top := t.TempDir()
			ran := filepath.Join(top, "ran")
			for _, tool := range []string{"docker", "podman", "dropdb", "mongosh", "pg_dump", "mongodump"} {
				script := "#!/bin/sh\n"
				if tool == c.copier {
					script += `case "$1 $2" in "volume rm") ;; *) ` + copying.does + "; exit;; esac\n"
				}
				script += `echo "$` + keep.Named + ` ` + tool + ` $*" >>` + ran + "\n"
				if err := os.WriteFile(filepath.Join(top, tool), []byte(script), 0o755); err != nil {
					t.Fatal(err)
				}
			}
			run := exec.Command("sh", "-c", line)
			run.Env = []string{"HOME=" + top, "PATH=" + top + ":/usr/bin:/bin"}
			out, err := run.CombinedOutput()
			got, _ := os.ReadFile(ran)
			want := ""
			if copying.deletes {
				want = "shop " + c.deletes + "\n"
			}
			if string(got) != want || copying.deletes != (err == nil) {
				t.Errorf("%s, when %s: ran %q, want %q (%v %s)", c.typed, name, got, want, err, out)
			}
		}
	}
}
