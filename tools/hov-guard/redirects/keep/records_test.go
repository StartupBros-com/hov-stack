package keep

import (
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"strings"
	"testing"
)

// The only copies: the store of work not pushed yet, the records of past sessions and
// the notes agents keep. No checkout or remote holds any of them.
func TestTheOnlyCopies(t *testing.T) {
	w, root := machine(t)
	home := w.Home
	store := home + "/backups/copies"
	projects := home + "/.claude/projects"
	archive := home + "/.local/share/session-archive"
	for _, file := range []string{
		store + "/" + StoreMark, store + "/blobs/aa/one", root + "/tmp/store/" + StoreMark, root + "/tmp/store/blobs/one",
		projects + "/-app/one.jsonl", projects + "/-app/memory/note.md", projects + "/-app/one/subagents/a.jsonl",
		projects + "/-other/two.jsonl", projects + "/-emptied/three.jsonl",
		archive + "/data/2026/one.zst", archive + "/state.sqlite3", home + "/.local/share/other/x",
		home + "/.codex/sessions/2026/one.jsonl", home + "/marked/sub/" + StoreMark + "/x",
	} {
		writeFile(t, file, "work\n")
	}
	mkdir(t, projects+"/-emptied/memory")
	if err := os.Symlink(projects+"/-app/memory", projects+"/-other/memory"); err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		name      string
		cwd       string // "" is the lab's root
		operands  []string
		onPurpose string
		path      string // the folder a refusal is about, "" when the removal may run
		fixed     bool
	}{
		{name: "the store", operands: []string{store}, path: store, fixed: true},
		{name: "the store on purpose", operands: []string{store}, onPurpose: store, path: store, fixed: true},
		{name: "a part of the store", operands: []string{store + "/blobs"}, path: store + "/blobs"},
		{name: "a part of a part", cwd: store, operands: []string{"blobs/aa"}, path: store + "/blobs/aa"},
		{name: "a part on purpose", operands: []string{store + "/blobs"}, onPurpose: store + "/blobs"},
		{name: "the folder that holds the store", operands: []string{home + "/backups"}, path: home + "/backups", fixed: true},
		{name: "a throwaway store", operands: []string{root + "/tmp/store"}},
		{name: "a folder with the marker's name is no marker", operands: []string{home + "/marked"}},

		{name: "every session", operands: []string{projects}, path: projects, fixed: true},
		{name: "the folder above them, on purpose", operands: []string{home + "/.claude"}, onPurpose: home + "/.claude", path: home + "/.claude", fixed: true},
		{name: "a project with notes", operands: []string{projects + "/-app"}, path: projects + "/-app"},
		{name: "its notes", operands: []string{projects + "/-app/memory"}, path: projects + "/-app/memory"},
		{name: "its notes through another project's link", operands: []string{projects + "/-other/memory/"}, path: projects + "/-app/memory"},
		{name: "the link itself", operands: []string{projects + "/-other/memory"}},
		{name: "a project whose notes are a link", operands: []string{projects + "/-other"}},
		{name: "a project whose notes folder is empty", operands: []string{projects + "/-emptied"}},
		{name: "one session's helpers", operands: []string{projects + "/-app/one"}},
		{name: "every project by name", cwd: projects, operands: []string{"-other", "-app"}, path: projects + "/-app"},

		{name: "the archive", operands: []string{archive}, path: archive, fixed: true},
		{name: "a part of it", operands: []string{archive + "/data/2026"}, path: archive + "/data/2026"},
		{name: "the folder above the archive", operands: []string{home + "/.local/share"}, path: home + "/.local/share", fixed: true},
		{name: "its neighbour", operands: []string{home + "/.local/share/other"}},
		{name: "the other tool's sessions", operands: []string{home + "/.codex/sessions"}, path: home + "/.codex/sessions", fixed: true},
	} {
		t.Run(c.name, func(t *testing.T) {
			cwd := c.cwd
			if cwd == "" {
				cwd = root
			}
			want := ""
			if c.path != "" {
				want = Records
			}
			v := w.Removal(cwd, c.operands, c.onPurpose)
			if v.Reason != want || v.Path != c.path || v.Fixed != c.fixed {
				t.Fatalf("got reason=%q path=%q fixed=%v, want reason=%q path=%q fixed=%v", v.Reason, v.Path, v.Fixed, want, c.path, c.fixed)
			}
			if want != "" && !strings.Contains(strings.Join(Explain(v), " "), "only copy") {
				t.Errorf("the refusal does not say why: %q", Explain(v))
			}
		})
	}
}

// A record folder that is a link to another disk is kept where it really is.
func TestAnArchiveOnAnotherDisk(t *testing.T) {
	w, root := machine(t)
	disk := root + "/disk2"
	link := w.Home + "/.local/share/session-archive"
	writeFile(t, disk+"/archive/data/one.zst", "work\n")
	mkdir(t, w.Home+"/.local/share")
	if err := os.Symlink(disk+"/archive", link); err != nil {
		t.Fatal(err)
	}
	for operand, want := range map[string]string{
		disk: disk, disk + "/archive": disk + "/archive", disk + "/archive/data": disk + "/archive/data", link + "/": disk + "/archive",
	} {
		if v := w.Removal("/", []string{operand}, ""); v.Reason != Records || v.Path != want {
			t.Errorf("%s: %+v", operand, v)
		}
	}
}
