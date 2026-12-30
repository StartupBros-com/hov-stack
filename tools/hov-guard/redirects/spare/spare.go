// Package spare keeps a copy of the work Git does not hold, for the command that turns out
// to destroy it. Before a command runs, the small files of its checkout that are in no
// commit (untracked, ignored or edited) are copied to a private folder outside the home
// folder; so is what a delete names outside any checkout. After it has run, the ones it
// deleted or emptied are set aside for two weeks, and the agent is told how to put them
// back. It refuses nothing, and nothing that goes wrong here holds a command up.
package spare

import (
	"bytes"
	"context"
	"crypto/sha1"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"maps"
	"os/exec"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// Switch turns the copies off, or names another folder for them.
const Switch = "HOV_GUARD_KEEP"

// What is copied, and how long a command may wait for it.
const (
	largest  = 5 << 20   // one file
	together = 200 << 20 // one checkout
	outside  = 50 << 20  // one folder outside any
	backup   = 500 << 20 // the old files in one such folder that a command writes over
	most     = 1000      // files of one checkout
	reach    = 4         // checkouts one command can name, and folders outside any
	stays    = 14 * 24 * time.Hour
	pause    = 15 * time.Second // before a checkout that took too long to list is listed again
	rest     = 10 * time.Minute // the same when it takes too long every time: each pause is twice the last
	busy     = 10 * time.Minute // a command that has no hook after it counts as running this long
	small    = 100 << 10        // a version this small is kept every time
)

var (
	ceiling   = int64(2 << 30) // all copies on this machine but those an agent was told of
	promised  = int64(5 << 30) // the ones it was told of; the largest go first
	spareDisk = int64(1 << 30) // what a copy must leave free on the disk
	listing   = time.Second
	working   = 2 * time.Second
	waiting   = 2 * time.Second        // for another session in the same checkout
	fits      = 8000                   // characters of a message
	answers   = 300 * time.Millisecond // for a look whether they are there
	patience  = 4 * time.Second        // for all of them: what is left waits for the next command
	early     = 10 * time.Minute       // what was written this long before a session's first command can be its own
)

// scratch reports whether path is in a folder for throwaway work, and whether one that holds
// no work at all: the system's own, a cache or the trash. An agent does build things in a
// folder named tmp below the home folder.
var scratch = func(path string) (is, idle bool) {
	where := keep.Here()
	// A Mac's own names for them are links, and a command's text has those names. The last three
	// are the kernel's: "rm x 2>/dev/null" names one. External disks can be below /run.
	for _, root := range append(where.Scratch, "/tmp", "/var/tmp", "/var/folders", "/dev", "/proc", "/sys") {
		if path == root || strings.HasPrefix(path, root+"/") {
			return true, true
		}
	}
	in := path + "/x" // a cache is one from its own folder on
	if where.Temporary(in) && aside.MatchString(in) {
		return true, true
	}
	return where.Temporary(path), false
}

var aside = regexp.MustCompile(`/(?:\.?cache|Caches|\.?Trash)/`)

// Event is a command, as the hook before it and the one after it are told of it.
type Event struct {
	Session string
	Command string
	Cwd     string // the folder it starts in
	Ends    string // the one the shell is in after it, if that is another
	Said    string // what it printed, as far as the hook after it is told
	Goes    bool   // it goes on in the background when that hook runs

	gone []string // checkouts of its session that are not there after it
}

// known is a file that has a copy, as it was when it was copied.
type known struct {
	Size  int64  `json:"s"`
	Mtime int64  `json:"m"`
	Ctime int64  `json:"c"`
	Inode uint64 `json:"i"`
	By    string `json:"b,omitempty"` // the session that made it
	Edit  bool   `json:"e,omitempty"` // Git has another version of it
}

// run is a command of a session, and when it ran.
type run struct {
	By      string `json:"by"`
	Command string `json:"command"`
	Cwd     string `json:"cwd,omitempty"`
	From    int64  `json:"from"`
	To      int64  `json:"to,omitempty"`
}

// message is for the session whose command it is about, or for whichever is next.
type message struct {
	To   string `json:"to,omitempty"`
	Own  bool   `json:"own,omitempty"`  // it is about that session's own work, and nobody else's business
	Look bool   `json:"look,omitempty"` // its way back can take newer work away: it is for one who has read it
	Text string `json:"text"`
	At   int64  `json:"at"`
}

type checkout struct {
	Top   string           `json:"top"`
	Main  string           `json:"main,omitempty"` // the checkout this one is a worktree of
	Files map[string]known `json:"files"`
	Kept  map[string]int64 `json:"kept,omitempty"`  // until when a version that is written over is not news
	Tell  []message        `json:"tell,omitempty"`  // what the hook after a command says
	Slow  int64            `json:"slow,omitempty"`  // no listing before this time
	Rest  time.Duration    `json:"rest,omitempty"`  // the last pause, while every listing takes too long
	Filed []string         `json:"filed,omitempty"` // the notes on edits that the last hook has filed
	Seen  int64            `json:"seen,omitempty"`  // the last listing
	Left  bool             `json:"left,omitempty"`  // it left something new without a copy
	Busy  []run            `json:"busy,omitempty"`  // the commands that have not come back
	Did   []run            `json:"did,omitempty"`   // the ones that have, since the last listing
	Here  map[string]int64 `json:"here,omitempty"`  // the sessions at work here, and when last
	Hears map[string]int64 `json:"hears,omitempty"` // those that have a hook after a command, and when last
	Link  bool             `json:"link,omitempty"`  // the folder is one by a link

	dir   string
	came  time.Time // when this hook came
	until time.Time // when to leave the rest for the next command
	bytes int64
	names []string            // for a folder outside any checkout: what a delete names there
	over  map[string]bool     // and which of those a command writes over instead
	off   map[string][]string // the programs of the checkout that Git is not to run
	from  *string             // what moved has found
	texts map[string]*reading
	leads map[string]*spots
	found map[string]known // the changes that settle has looked at
}

// Before copies what a command could destroy.
func Before(ev Event) {
	if ev.Command == "" || Reads(ev.Command) {
		return
	}
	if store, err := open(); err == nil {
		starts(store, ev)
		begins(store, ev)
	}
	each(ev, func(store string, c *checkout) {
		if !c.restoredBy(ev.Command) {
			c.settle(ev, false)
			c.clear()
			c.copy(store, ev.Session)
		}
		if said := c.commits(ev, false); said != "" {
			c.Tell = append(c.Tell, message{Text: said, At: time.Now().Unix()})
		}
		now := time.Now()
		c.Here[ev.Session] = now.Unix()
		c.Busy = append(c.Busy, run{By: ev.Session, Command: ev.Command[:min(len(ev.Command), 32<<10)], Cwd: ev.Cwd, From: now.UnixNano()})
	})
}

var wayBack = regexp.MustCompile(`To get it back: (sh '(?:[^'\n]|'\\'')*')`)

// brief makes one message of many, as after a script that took a folder with all the projects in
// it. Claude Code shows 2,000 characters of one that is over 10,000, and keeps the rest in a folder
// that can be among what is gone. So the ways back go into one script, with what is said of each.
// It does not run those that could take newer work away.
func brief(store string, said []message, at []string) string {
	var all []string
	for _, one := range said {
		all = append(all, one.Text)
	}
	text := strings.Join(all, "\n")
	if len(text) <= fits || !wayBack.MatchString(text) {
		return text
	}
	var script strings.Builder
	script.WriteString("#!/bin/sh\n# The ways back of one long message of hov-guard. Each line works alone too.\nfailed=0\n")
	runs, shown := 0, 0
	for _, one := range said {
		for line := range strings.Lines(one.Text) {
			script.WriteString("# " + strings.TrimSuffix(line, "\n") + "\n")
		}
		ways := wayBack.FindAllStringSubmatch(one.Text, -1)
		if (one.Look || one.Own) && len(ways) > 0 {
			script.WriteString("# This one is not run from here.\n")
			shown++
			continue
		}
		for _, way := range ways {
			script.WriteString(way[1] + " || failed=1\n")
			runs++
		}
	}
	script.WriteString("exit $failed\n")
	path := filepath.Join(store, fmt.Sprintf(".all-%s-%d", time.Now().Format("20060102-150405.000"), os.Getpid()))
	if os.WriteFile(path, []byte(script.String()), 0o600) != nil {
		return text
	}
	text = fmt.Sprintf("hov-guard: work that Git does not hold was deleted or overwritten in %s: %s. It is kept for two weeks. What is gone from each, and the way back for it alone, is in %s: read that first, and put back only what your command took.",
		plural(len(at), "folder"), sample(at), path)
	what := "all of it"
	if shown > 0 {
		text += fmt.Sprintf(" The script does not run the way back of %s in it, which could put an old file over newer work or bring back what was meant to go: look at each.", plural(shown, "message"))
		what = "the rest"
	}
	if runs > 0 {
		text += " To get " + what + " back: sh " + quoted(path)
	}
	return text
}

// restoredBy reports whether the command puts these copies back and does nothing else.
func (c *checkout) restoredBy(command string) bool {
	path := filepath.Join(c.dir, "restore")
	command = strings.TrimSpace(strings.TrimSuffix(strings.TrimSpace(command), "2>&1"))
	for _, shell := range []string{"sh ", "bash "} {
		if rest, ok := strings.CutPrefix(command, shell); ok && (rest == path || rest == quoted(path) || rest == `"`+path+`"`) {
			return true
		}
	}
	return false
}

// After sets aside what the command destroyed, and returns what to tell the agent.
func After(ev Event) string {
	if ev.Command == "" || Reads(ev.Command) {
		return ""
	}
	var said []message
	var at, done []string
	store, err := open()
	if err != nil {
		return unusable(err)
	}
	if from := started(store, ev); from != "" {
		ev.Cwd, ev.Ends = from, ev.Cwd
	}
	var owed []string
	ev.gone, owed = missing(store, ev.Session)
	var heard, others []passed
	for _, one := range workIn(store, ev.Session).Also {
		if one.To != ev.Session {
			continue
		}
		heard, said = append(heard, one), append(said, one.message)
		if !slices.Contains(at, one.Top) {
			at = append(at, one.Top)
		}
	}
	each(ev, func(store string, c *checkout) {
		back := time.Now()                      // what changes from here on is not this command's, and settle can miss it
		during := !slices.Contains(owed, c.Top) // it was there when this one began
		c.settle(ev, during)
		if !ev.Goes {
			c.done(ev, back)
		}
		c.Hears[sessionOf(ev.Session)] = time.Now().Unix()
		had := len(said)
		said = append(said, c.told(ev.Session)...)
		if lost := c.commits(ev, during); lost != "" {
			said = append(said, message{Text: lost})
		}
		if !slices.ContainsFunc(c.Tell, func(m message) bool { return sessionOf(m.To) == sessionOf(ev.Session) }) {
			done = append(done, c.Top) // else another agent of the session is still to hear of it
		}
		if _, _, named := c.whose(ev, ".git/HEAD", during); !named && slices.Contains(ev.gone, c.Top) {
			for _, one := range said[had:] {
				if !one.Own { // that is about its own work, and nobody else's business
					others = append(others, passed{one, c.Top})
				}
			}
		}
		if len(said) > had && !slices.Contains(at, c.Top) {
			at = append(at, c.Top)
		}
		c.clear()
		if c.names == nil { // what this one wrote can be gone before the next one starts
			c.copy(store, ev.Session)
		}
		if room(store, 0) != nil {
			for _, one := range short(store) {
				said = append(said, message{Text: one})
			}
		}
	})
	comesBack(store, ev, done, heard, others)
	return brief(store, said, at)
}

var goes = regexp.MustCompile(`\b(?:cd|pushd|popd)\b`)

// startOf is where the folder that a command started in is noted until it comes back: the hook
// after it is given the one that a cd in it led to. Two of the same command take a line each.
func startOf(store string, ev Event) string {
	return filepath.Join(store, fmt.Sprintf(".from-%x", sha256.Sum256([]byte(ev.Session+"\x00"+ev.Command)))[:30])
}

func starts(store string, ev Event) {
	if !goes.MatchString(ev.Command) || !filepath.IsAbs(ev.Cwd) || strings.Contains(ev.Cwd, "\n") {
		return
	}
	if note, err := os.OpenFile(startOf(store, ev), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600); err == nil {
		note.WriteString(ev.Cwd + "\n")
		note.Close()
	}
}

func started(store string, ev Event) (from string) {
	if !goes.MatchString(ev.Command) {
		return ""
	}
	text, err := os.ReadFile(startOf(store, ev))
	if err != nil {
		return ""
	}
	rest, last, _ := cutLast(strings.TrimSuffix(string(text), "\n"), "\n")
	if rest == "" || os.WriteFile(startOf(store, ev), []byte(rest+"\n"), 0o600) != nil {
		os.Remove(startOf(store, ev))
	}
	if !filepath.IsAbs(last) {
		return ""
	}
	return last
}

func cutLast(text, at string) (before, after string, found bool) {
	if i := strings.LastIndex(text, at); i >= 0 {
		return text[:i], text[i+len(at):], true
	}
	return "", text, false
}

// Agent names a helper of a session. What it makes is the session's; what it writes into a file
// that others work on too is its own.
func Agent(session, helper string) string {
	if helper == "" {
		return session
	}
	return session + "#" + helper
}

func sessionOf(agent string) string {
	session, _, _ := strings.Cut(agent, "#")
	return session
}

// nobody is the maker of a text that no command shows.
const nobody = "?"

// both names whoever wrote what two agents have: "" for two sessions, and for two of one session
// that session with a helper of no name.
func both(one, other string) string {
	switch {
	case one == other || other == nobody:
		return one
	case one == nobody:
		return other
	case sessionOf(one) == sessionOf(other):
		return sessionOf(one) + "#"
	}
	return ""
}

// written is what an agent has just written with a tool of its own, on its way to the copies.
type written struct {
	By     string      `json:"by"`
	Path   string      `json:"path"`
	Is     known       `json:"is"`
	Mode   fs.FileMode `json:"mode"`
	Text   []byte      `json:"text"`
	Before []byte      `json:"before"` // what the tool found in the file, nil if that is not known
}

// Wrote copies a file that an agent has just written with a tool of its own: no command shows
// whose it is, and one of another agent that is running now can write over it. The text is put
// down first, and each files it. When that takes too long on a busy machine, the next hook does.
func Wrote(ev Event, path string, before []byte) {
	path, err := filepath.EvalSymlinks(path)
	if err != nil {
		return
	}
	ev.Command, ev.Cwd, ev.Said = "", filepath.Dir(path), ""
	store, err := open()
	if err != nil {
		return
	}
	for _, top := range reached(store, ev) {
		one := written{By: ev.Session, Before: before}
		if one.Path, err = filepath.Rel(top, path); err != nil || slices.Contains(strings.Split(one.Path, "/"), ".git") {
			return
		}
		now, info, err := look(path)
		if err != nil || !info.Mode().IsRegular() {
			return
		}
		one.Is, one.Mode = now, info.Mode().Perm()
		if one.Text, err = read(path); err != nil {
			return
		}
		if again, _, err := look(path); err != nil || !again.same(now) { // the text is what counts then
			one.Is = known{Size: int64(len(one.Text)), Ctime: now.Ctime}
		}
		if int64(len(before)) > largest {
			one.Before = nil
		}
		text, err := json.Marshal(one)
		dir := filepath.Join(folder(store, top), "written")
		if err != nil || room(store, int64(len(text))) != nil || os.MkdirAll(dir, 0o700) != nil {
			return
		}
		name := fmt.Sprintf("%d-%d", time.Now().UnixNano(), os.Getpid())
		if os.WriteFile(filepath.Join(dir, "."+name), text, 0o600) != nil || os.Rename(filepath.Join(dir, "."+name), filepath.Join(dir, name)) != nil {
			os.Remove(filepath.Join(dir, "."+name))
			return
		}
	}
	each(ev, func(string, *checkout) {})
}

// arrived files what agents have written since the last hook here, the oldest first. The notes go
// when the state is saved: a hook can be stopped at any time.
func (c *checkout) arrived(store string) {
	all, _ := os.ReadDir(filepath.Join(c.dir, "written"))
	filed := c.Filed
	c.Filed = nil
	for _, entry := range all {
		path := filepath.Join(c.dir, "written", entry.Name())
		if strings.HasPrefix(entry.Name(), ".") { // on its way, or left there
			if info, err := entry.Info(); err == nil && time.Since(info.ModTime()) > time.Minute {
				os.Remove(path)
			}
			continue
		}
		if slices.Contains(filed, entry.Name()) {
			os.Remove(path)
			continue
		}
		c.Filed = append(c.Filed, entry.Name())
		var one written
		if text, err := os.ReadFile(path); err == nil && json.Unmarshal(text, &one) == nil {
			c.wrote(store, one)
		}
	}
}

func (c *checkout) wrote(store string, one written) {
	ev, name, before, is, now := Event{Session: one.By, Cwd: filepath.Dir(filepath.Join(c.Top, one.Path))}, one.Path, one.Before, one.Text, one.Is
	c.Here[ev.Session] = time.Now().Unix()
	c.Hears[sessionOf(ev.Session)] = time.Now().Unix()
	was, had := c.Files[name]
	if !had && rebuilt(name) || had && was.By == one.By && was.same(now) {
		return
	}
	late := had && was.Ctime >= now.Ctime // the copy is of this version, or of one that came after it
	if late && !was.same(now) {
		// The other one stays when it has this edit in it. Else both are kept.
		if has, err := os.ReadFile(c.copyOf(name)); err == nil && goesOn(before, is, has) {
			was.By = both(was.By, ev.Session)
			c.Files[name] = was
			return
		}
		if there, _, err := look(filepath.Join(c.Top, name)); err != nil || !was.same(there) {
			c.setAside([]string{name}, false)
		}
	}
	now.By, now.Edit = ev.Session, !had || was.Edit
	if !utf8.Valid(is) || bytes.IndexByte(is, 0) >= 0 {
		before = nil // it reached the hook as other bytes
	}
	put := func(text []byte, mode fs.FileMode) bool {
		next := filepath.Join(c.dir, "next")
		os.Remove(next)
		return room(store, int64(len(text))) == nil && folders(c.Top, filepath.Join(c.dir, "files"), name, map[string]bool{}) == nil &&
			os.WriteFile(next, text, 0o600) == nil && os.Chmod(next, mode) == nil && os.Rename(next, c.copyOf(name)) == nil
	}
	last := sync.OnceValue(func() map[string][]byte { return c.committed(name) })
	if held, ok := last()[name]; !had && before != nil && !(ok && bytes.Equal(plainEnds(before), plainEnds(held))) {
		// nobody has copied it since it was changed: what the tool found is that copy
		if by := c.others(ev, name, before, last); int64(len(before)) <= largest && put(before, 0o600) {
			c.Files[name], had = known{Size: int64(len(before)), By: by, Edit: true}, true
		}
	}
	if had && !late {
		c.passed(ev, name, before, is, last)
	}
	if by := c.others(ev, name, before, last); by != ev.Session {
		theirs := without(before, last()[name])
		if left := without([]byte(strings.Join(theirs, "\n")), is); before == nil || len(left) < len(theirs) {
			now.By = both(by, ev.Session) // there is work of both in it
		}
	}
	if now.Size == 0 || now.Size > largest {
		c.forget(name)
		return
	}
	if put(is, one.Mode) {
		os.Chtimes(c.copyOf(name), time.Unix(0, now.Mtime), time.Unix(0, now.Mtime))
		c.Files[name] = now
		c.copied(store, now.Size)
	}
}

// goesOn reports whether a version of a file has the edit that made is of before.
func goesOn(before, is, has []byte) bool {
	added, removed := without(is, before), without(before, is)
	return len(without([]byte(strings.Join(added, "\n")), has)) == 0 && len(without([]byte(strings.Join(removed, "\n")), has)) == len(removed)
}

// clear drops the copies from a folder outside any checkout once no command that could need
// them is running.
func (c *checkout) clear() {
	if c.names != nil && len(c.Busy) == 0 {
		os.RemoveAll(filepath.Join(c.dir, "files"))
		c.Files = map[string]known{}
	}
}

// done notes that the event's command has come back.
func (c *checkout) done(ev Event, back time.Time) {
	for i, one := range c.Busy {
		if one.By == ev.Session && strings.HasPrefix(ev.Command, one.Command) {
			one.To = back.UnixNano()
			c.Busy = slices.Delete(c.Busy, i, i+1)
			c.Did = append(c.Did, one)
			break
		}
	}
	c.Did = c.Did[max(0, len(c.Did)-50):]
}

// told takes out the messages for a session. One whose own session does not come for it is
// for anybody, unless it is about that session's own work.
func (c *checkout) told(session string) (all []message) {
	c.Tell = slices.DeleteFunc(c.Tell, func(m message) bool {
		waits := time.Since(time.Unix(m.At, 0))
		if m.To != "" && m.To != session && waits < busy {
			return false
		}
		if m.Own && sessionOf(m.To) != sessionOf(session) {
			return waits > stays
		}
		all = append(all, m)
		return true
	})
	return all
}

// each runs work on every checkout the command can reach by the folder it runs in or a path
// it spells out, and on what it deletes elsewhere, one session at a time.
func each(ev Event, work func(store string, c *checkout)) {
	store, err := open()
	if err != nil {
		return
	}
	if due(store) {
		tidy(store)
	}
	start := time.Now()
	if first, err := os.OpenFile(firstOf(store, ev.Session), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600); err == nil {
		first.Close()
	}
	type target struct {
		top, dir string
		names    []string
		over     map[string]bool
	}
	var all []target
	tops := reached(store, ev)
	worked(store, ev.Session, tops)
	for _, top := range ev.gone {
		if !slices.Contains(tops, top) {
			tops = append(tops, top)
		}
	}
	for _, top := range tops {
		all = append(all, target{top: top, dir: folder(store, top)})
	}
	// A checkout that a command has just emptied, .git and all, is among both.
	found, over := places(store, ev)
	for top, names := range found {
		all = append(all, target{top, place(store, ev, top), names, over[top]})
	}
	for _, one := range all {
		top, dir := one.top, one.dir
		if time.Since(start) > patience {
			return
		}
		wait := min(waiting, patience-time.Since(start))
		if ev.Command == "" { // an edit is written down, and the next hook can file it
			wait /= 10
		}
		free := lock(filepath.Join(dir, "lock"), wait)
		if free == nil {
			if ev.Command != "" {
				keep.Record(map[string]any{"via": "copies", "reason": "others at work", "path": top})
			}
			continue
		}
		c := &checkout{Top: top, dir: dir}
		if text, err := os.ReadFile(filepath.Join(dir, "state.json")); err == nil && json.Unmarshal(text, c) != nil {
			*c = checkout{}
		}
		c.Top, c.dir, c.names, c.over, c.came, c.until = top, dir, one.names, one.over, start, start.Add(patience)
		c.Files, c.Kept = renamed(c.Files, unescaped), renamed(c.Kept, unescaped)
		if c.Here == nil {
			c.Here = map[string]int64{}
		}
		if c.Hears == nil {
			c.Hears = map[string]int64{}
		}
		for session, last := range c.Hears {
			if start.Sub(time.Unix(last, 0)) > stays {
				delete(c.Hears, session)
			}
		}
		for session, last := range c.Here {
			if start.Sub(time.Unix(last, 0)) > 12*time.Hour {
				delete(c.Here, session)
			}
		}
		c.Busy = slices.DeleteFunc(c.Busy, func(one run) bool { return start.UnixNano()-one.From > int64(busy) })
		if one.names == nil {
			c.arrived(store)
		}
		work(store, c)
		if c.save() {
			for _, name := range c.Filed {
				os.Remove(filepath.Join(dir, "written", name))
			}
		}
		free()
	}
}

var errOff = errors.New("off")

// open is the folder for all copies. It is in a place anybody can write to, so one that is
// not this user's own, or that others could have put something in, is left alone.
func open() (string, error) {
	base := os.Getenv(Switch)
	switch {
	case base == "off":
		return "", errOff
	case !filepath.IsAbs(base) || os.MkdirAll(base, 0o700) != nil:
		base = shared()
	}
	store := filepath.Join(base, "hov-guard-"+account())
	if err := create(store); err != nil && !errors.Is(err, fs.ErrExist) {
		return "", err
	} else if err == nil {
		os.WriteFile(filepath.Join(store, "README"), []byte(about), 0o600)
		os.WriteFile(filepath.Join(store, ".full"), nil, 0o600) // a full disk has no room for it
		os.Chtimes(filepath.Join(store, ".full"), time.Time{}, time.Unix(0, 0))
	}
	info, err := os.Lstat(store)
	if err != nil {
		return "", err
	}
	if !info.IsDir() || !own(store, info) {
		return "", fmt.Errorf("%s is not a folder that only you can write to", store)
	}
	return store, nil
}

const about = `hov-guard keeps copies here of small files that Git does not hold, such as .env, a local
database or an edit that is not committed. Each folder is one checkout.

  sh <folder>/restore                puts back what the last command took, unless that is
                                     set aside already, and lists all that was set aside
  sh <folder>/taken/<time>/restore   puts back what one command deleted or emptied

Copies go after two weeks. To keep none: HOV_GUARD_KEEP=off
`

// folder is where the copies of one checkout are.
func folder(store, top string) string {
	name := []byte(filepath.Base(top))
	for i, c := range name {
		if !strings.ContainsRune("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.", rune(c)) {
			name[i] = '_'
		}
	}
	sum := sha256.Sum256([]byte(top))
	return filepath.Join(store, fmt.Sprintf("%.40s-%x", name, sum[:4]))
}

// lock waits a moment for the session that is at work in the checkout.
func lock(path string, waiting time.Duration) (free func()) {
	for late := time.Now().Add(waiting); ; time.Sleep(10 * time.Millisecond) {
		if os.MkdirAll(filepath.Dir(path), 0o700) != nil {
			return nil
		}
		f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR|plainly, 0o600)
		if err != nil && !errors.Is(err, fs.ErrNotExist) {
			return nil
		}
		if err == nil {
			if hold(f) {
				// The folder can have been removed since it was opened, and the lock with it.
				held, err := f.Stat()
				if there, no := os.Lstat(path); err == nil && no == nil && os.SameFile(held, there) {
					return func() { f.Close() }
				}
			}
			f.Close()
		}
		if time.Now().After(late) {
			return nil
		}
	}
}

// What ends a word in most commands.
const ends = "\\s'\"`;|&<>()=,:"

var spelled = regexp.MustCompile("[^" + ends + "]+")

// words are the paths a command spells out, and the words that could be one, each once. What the
// shell itself is given comes before the rest of a long script. No path is as long as 4 KB, and
// looking for one that is takes seconds.
func words(command string) (words []string) {
	all, seen := spelled.FindAllString(filepath.Spelled(command), 20_000), map[string]bool{}
	first := min(400, len(all))
	for _, word := range slices.Concat(all[:first], arguments(command), all[first:]) {
		if !seen[word] && len(words) < 5000 && len(word) < 4<<10 && !strings.Contains(word, "\n") {
			seen[word] = true
			words = append(words, atHome(word))
		}
	}
	return words
}

// atHome writes the home folder out.
func atHome(word string) string {
	for _, name := range []string{"~", "$HOME", "${HOME}"} {
		if rest, ok := strings.CutPrefix(word, name); ok && (rest == "" || rest[0] == '/') {
			home, _ := os.UserHomeDir()
			return filepath.FromShell(home + rest)
		}
	}
	return filepath.FromShell(word)
}

// reached lists the checkouts a command can reach, the one it runs in first. One that is
// gone counts while there are copies of it.
func reached(store string, ev Event) (tops []string) {
	home, _ := os.UserHomeDir()
	if real, err := filepath.EvalSymlinks(home); err == nil {
		home = real
	}
	asked := map[string]bool{}
	climb := func(path string) {
		for dir := filepath.Clean(path); dir != "/" && dir != "." && dir != home && !asked[dir]; dir = filepath.Dir(dir) {
			asked[dir] = true
			if !isCheckout(dir) {
				if _, err := os.Lstat(filepath.Join(folder(store, dir), "state.json")); err != nil {
					continue
				}
			}
			if real, err := filepath.EvalSymlinks(dir); err == nil {
				dir = real
			}
			if _, idle := scratch(dir); !idle && dir != home && !slices.Contains(tops, dir) {
				tops = append(tops, dir)
			}
			return
		}
	}
	if !filepath.IsAbs(ev.Cwd) {
		return nil
	}
	climb(ev.Cwd)
	if filepath.IsAbs(ev.Ends) {
		climb(ev.Ends)
	}
	lists := [][]string{words(ev.Command)}
	if removing.MatchString(ev.Command) { // where it deletes has places of its own
		lists = append(lists, ev.doomed())
	}
	for _, named := range lists {
		most := len(tops) + reach
		for _, word := range named {
			if len(tops) >= most {
				break
			}
			switch {
			case strings.HasPrefix(word, "/"):
				climb(word)
			case !strings.HasPrefix(word, "-"): // a checkout in this one, or in this folder
				climb(filepath.Join(ev.Cwd, word))
			}
		}
	}
	return tops
}

// place is where the copies of a folder outside any checkout are: for one command only.
func place(store string, ev Event, top string) string {
	return folder(store, top+"\x00"+sessionOf(ev.Session))
}

// places are the folders outside any checkout in which a command deletes something by name,
// or writes over a file, each with those names: "." for all of it. over has the files that are
// written over and have been left alone for a day. What is gone counts while there are copies.
func places(store string, ev Event) (found map[string][]string, over map[string]map[string]bool) {
	found, over = map[string][]string{}, map[string]map[string]bool{}
	if !filepath.IsAbs(ev.Cwd) {
		return found, over
	}
	home, _ := os.UserHomeDir()
	copied := func(top string) bool {
		_, err := os.Lstat(filepath.Join(place(store, ev, top), "files"))
		return err == nil
	}
	var paths []string
	if removing.MatchString(ev.Command) {
		paths = ev.doomed()
	}
	doomed, anew := len(paths), ev.written()
	for i, path := range slices.Concat(paths, anew, ev.changed()) {
		old := false
		if i >= doomed { // a file that nobody has touched for a day: an old backup, a letter
			info, err := os.Lstat(path)
			if err != nil || !info.Mode().IsRegular() || printed[filepath.Ext(path)] {
				continue
			}
			if old = time.Since(info.ModTime()) >= 24*time.Hour; !old && !copied(filepath.Dir(path)) {
				continue
			}
		}
		if is, _ := scratch(path); is || path == "/" || path == home || strings.HasPrefix(home, path+"/") || rebuilt(filepath.Base(path)) || inside(path, home) {
			continue
		}
		top, name := path, "."
		if info, err := os.Lstat(path); !copied(path) && (err != nil || !info.IsDir()) {
			top, name = filepath.Dir(path), filepath.Base(path)
			if err != nil && !copied(top) {
				continue
			}
		}
		if top == "/" || len(found) == reach && found[top] == nil {
			continue
		}
		found[top] = append(found[top], name)
		if old && name != "." && i < doomed+len(anew) {
			if over[top] == nil {
				over[top] = map[string]bool{}
			}
			over[top][name] = true
		}
	}
	return found, over
}

// printed are files that a program writes anew each time.
var printed = map[string]bool{".log": true, ".out": true, ".err": true, ".tmp": true, ".lock": true}

// backups are files that hold what is hard to make again. Outside a checkout, all that changed
// since a session's first command is taken to be its own, and a session can go on for days: the
// dump that a timer made on its second day is not.
var backups = func() map[string]bool {
	ends := map[string]bool{}
	for _, end := range strings.Fields(".sql .dump .bak .db .sqlite .sqlite3 .rdb .tar .tgz .gz .bz2 .xz .zst .zip .7z") {
		ends[end] = true
	}
	return ends
}()

// program reports a file that a build makes, for Linux, macOS or Windows.
func program(path string) bool {
	f, err := plain(path)
	if err != nil {
		return false
	}
	defer f.Close()
	head := make([]byte, 4)
	if _, err := io.ReadFull(f, head); err != nil {
		return false
	}
	switch string(head) {
	case "\x7fELF", "\xcf\xfa\xed\xfe", "\xca\xfe\xba\xbe":
		return true
	}
	return string(head[:2]) == "MZ" && head[3] == 0
}

// isCheckout reports whether a folder is the top of one. An empty .git, which some sandboxes
// leave behind, does not make it one.
func isCheckout(dir string) bool {
	at := filepath.Join(dir, ".git")
	info, err := os.Lstat(at)
	if err == nil && info.IsDir() {
		_, err = os.Lstat(filepath.Join(at, "HEAD"))
	}
	return err == nil
}

// inside reports a path in a Git checkout or a repository. A home folder that is one itself
// does not count: its checkout is not copied.
func inside(path, home string) bool {
	there := func(name string) bool {
		_, err := os.Lstat(filepath.Join(path, name))
		return err == nil
	}
	for ; path != "/" && path != home; path = filepath.Dir(path) {
		if isCheckout(path) || there("HEAD") && there("objects") {
			return true
		}
	}
	return false
}

func (c *checkout) copyOf(path string) string { return filepath.Join(c.dir, "files", path) }

// JSON has no way to write a name that is not UTF-8.
func escaped(name string) string {
	if utf8.ValidString(name) && !strings.HasPrefix(name, "\x00") {
		return name
	}
	return "\x00" + strconv.QuoteToASCII(name)
}

func unescaped(name string) string {
	if quoted, ok := strings.CutPrefix(name, "\x00"); ok {
		if plain, err := strconv.Unquote(quoted); err == nil {
			return plain
		}
	}
	return name
}

func renamed[V any](from map[string]V, name func(string) string) map[string]V {
	to := make(map[string]V, len(from))
	for path, value := range from {
		to[name(path)] = value
	}
	return to
}

func (c *checkout) save() bool {
	out := *c
	out.Files, out.Kept = renamed(c.Files, escaped), renamed(c.Kept, escaped)
	text, err := json.Marshal(out)
	if err != nil {
		return false
	}
	staged := filepath.Join(c.dir, "state.new")
	return os.WriteFile(staged, text, 0o600) == nil && os.Rename(staged, filepath.Join(c.dir, "state.json")) == nil
}

func look(path string) (known, fs.FileInfo, error) {
	info, err := os.Lstat(path)
	if err != nil {
		return known{}, nil, err
	}
	changed, inode := record(info)
	return known{Size: info.Size(), Mtime: info.ModTime().UnixNano(), Ctime: changed, Inode: inode}, info, nil
}

func (k known) same(now known) bool {
	return k.Size == now.Size && k.Mtime == now.Mtime && k.Ctime == now.Ctime && k.Inode == now.Inode
}

// A loss is a version of a file that is not in the checkout any more.
type loss struct {
	path string
	gone bool // the file itself is
	most bool // or less than half its size is left
	edit bool // or an edit in it that another agent made
	back bool // or every edit: the file is as it is committed
	told bool
	near bool   // the command ran meanwhile, and nothing in it names the file
	far  bool   // and most likely it was not that command, or nobody knows of any
	lost bool   // the command works in a folder that nobody can tell
	temp bool   // the file is in a folder that a program made for itself
	came bool   // the command moved it, and it is there under a new name
	away bool   // or it is not where the command says
	sure bool   // nor can it be anywhere else
	late bool   // there was no time to look
	by   string // the session whose command took it, "" when nobody can say
}

// lacks says whether a text is without most of what the copy of a file has, or of an edit that
// another agent made in it. last gives what the last commit has.
func (c *checkout) lacks(one *loss, is []byte, took Event, ran bool, last func() map[string][]byte) (lacks, sure bool) {
	was, err := os.ReadFile(c.copyOf(one.path))
	if err != nil {
		return false, false
	}
	if bytes.Equal(was, is) {
		return false, false
	}
	have := c.Files[one.path]
	one.most = int64(len(is)) < have.Size/2
	lacks, sure = erased(was, is, took.Command, ran)
	back := ran && discards.MatchString(took.Command) && !commits.MatchString(took.Command) && (one.lost || c.spots(took).inside(c.Top))
	theirs := have.By != took.Session || took.Session == "" // two that nobody knows are not one
	if have.Edit && (back || theirs) {
		held, ok := last()[one.path]
		one.back = ok && back && bytes.Equal(plainEnds(is), plainEnds(held))
		if ok && theirs {
			gone, clear := c.undone(one.path, was, held, is, have.By != "" && have.By != nobody && !strings.HasSuffix(have.By, "#"))
			if gone && !clear && ran && givesOut.MatchString(took.Command) && !discards.MatchString(took.Command) && !commits.MatchString(took.Command) && bytes.Equal(plainEnds(is), plainEnds(held)) {
				one.back = true // an edit of a line or two, and the command left nothing of it
				return true, true
			}
			if gone && (clear || !lacks && have.Size <= small) {
				one.edit, lacks, sure = true, true, clear
			}
		}
		if one.back {
			one.edit = one.edit && sure
			return true, true
		}
	}
	return lacks, sure
}

// passed keeps what went from a file around an edit that an agent made with a tool of its own:
// before is what the tool found in it, nil when nobody can say, and is what it left. What a
// command had taken out by then is a loss like any other. What the tool itself took out of the
// work of others is kept without a word, as the agent had read it.
func (c *checkout) passed(ev Event, path string, before, is []byte, last func() map[string][]byte) {
	if before != nil {
		took, ran, named := c.whose(ev, path, false)
		one := loss{path: path, by: took.Session, near: !named, far: !ran || !named && !c.likely(took, path), lost: ran && c.spots(took).lost}
		if gone, sure := c.lacks(&one, before, took, ran, last); gone {
			// Its own maker has just read the file.
			one.told = sure && (ran && !c.meant(took, path, c.Files[path], one) || !ran && one.edit && c.Files[path].By != ev.Session && !c.throwaway())
			c.keep(ev, []loss{one})
			return
		}
	}
	if c.Files[path].By == ev.Session {
		if before != nil || len(c.Busy) == 0 {
			return
		}
		ev = Event{} // a command could have done it
	}
	if gone, _ := c.lacks(&loss{path: path}, is, ev, false, last); gone {
		c.setAside([]string{path}, false)
	}
}

// others says whose work an agent's own tool found in a file.
func (c *checkout) others(ev Event, path string, before []byte, last func() map[string][]byte) string {
	was, had := c.Files[path]
	var known []byte
	if had {
		known, _ = os.ReadFile(c.copyOf(path))
	} else if before != nil {
		known = last()[path]
	}
	switch {
	case before == nil && !had:
		return ev.Session
	case before == nil || bytes.Equal(plainEnds(before), plainEnds(known)):
		return was.By
	}
	by := c.maker(path, 0, ev.Session) // it changed since it was copied
	if had {
		by = both(was.By, by)
	}
	return by
}

// settle compares the files with their copies. A copy that has more than the file still has
// is set aside. after says that the event's command has just run; else what is found came
// about between two commands: by one that is still running, an editor or a person.
func (c *checkout) settle(ev Event, after bool) {
	if c.found == nil {
		c.found = map[string]known{}
	}
	var lost []loss
	last := sync.OnceValue(func() map[string][]byte { return c.committed() })
	for path, was := range c.Files {
		now, info, err := look(filepath.Join(c.Top, path))
		if err == nil && was.same(now) || err != nil && !errors.Is(err, fs.ErrNotExist) && !errors.Is(err, syscall.ENOTDIR) {
			continue
		}
		if c.compared(path, now) {
			continue
		}
		c.found[path] = now
		took, ran, named := c.whose(ev, path, after)
		one := loss{path: path, by: took.Session, near: !named, far: !ran || !named && !c.likely(took, path), lost: ran && c.spots(took).lost}
		switch {
		case err != nil:
			one.gone = true
			if was.Edit && was.By != took.Session {
				_, one.edit = last()[path]
			}
			one.told = !ran || !c.meant(took, path, was, one)
			if !one.told && c.moves(took, path) && !c.mine(took, path, was, one) {
				c.follow(took, &one)
			}
		case !info.Mode().IsRegular():
			one.most = true
			one.told = ran && !c.meant(took, path, was, one)
		case was.Size > largest: // too much to look at line by line
			is, sure := c.begins(filepath.Join(c.Top, path), path)
			if is {
				others := len(c.Busy)
				if after && !ev.Goes {
					others--
				}
				if !c.over[path] && others <= 0 { // it is not copied again, and would be compared each time
					c.forget(path)
				}
				continue
			}
			one.most = now.Size < was.Size/2
			one.told = sure && ran && !c.meant(took, path, was, one)
		default:
			is, err := read(filepath.Join(c.Top, path))
			if err != nil {
				continue
			}
			gone, sure := c.lacks(&one, is, took, ran, last)
			if !gone {
				continue
			}
			sure = sure || c.replaces(took, path, was) && c.another(path, is)
			one.told = sure && (ran && !c.meant(took, path, was, one) || !ran && one.edit && c.news(now))
		}
		if one.told && !one.gone && !one.most && program(filepath.Join(c.Top, path)) && program(c.copyOf(path)) {
			one.told = false // a newer build of it, or another version
		}
		one.temp = c.passing(path)
		if main, ok := journalOf(path); ok && one.told {
			_, err := os.Lstat(filepath.Join(c.Top, main))
			one.told = err != nil
		}
		lost = append(lost, one)
	}
	c.keep(ev, lost)
}

// compared reports whether settle has looked at the file as it is now.
func (c *checkout) compared(path string, now known) bool {
	seen, ok := c.found[path]
	return ok && seen.same(now)
}

// news reports whether a file went on after the last command came back: what changed before that
// was looked at then.
func (c *checkout) news(now known) bool {
	return !c.throwaway() && !slices.ContainsFunc(c.Did, func(one run) bool { return now.Ctime <= one.To })
}

func (c *checkout) throwaway() bool {
	is, _ := scratch(c.Top)
	return is
}

// keep sets the lost versions aside and says so to whoever took them, or else to the one whose
// work it was.
func (c *checkout) keep(ev Event, lost []loss) {
	if len(lost) == 0 {
		return
	}
	sort.Slice(lost, func(i, j int) bool { return lost[i].path < lost[j].path })
	shown := strings.Contains(ev.Said, "To get it back: ") || strings.Contains(ev.Said, "To get them back: ")
	still := c.held(lost)
	elsewhere := maps.Clone(still)
	c.alsoAt(ev, lost, still)
	// When one of those that a command moved is here under its new name, the others took that
	// name before it, or one like it.
	arrived := slices.ContainsFunc(lost, func(one loss) bool { return one.came || one.away && still[one.path] && !elsewhere[one.path] })
	for i := range lost {
		if one := &lost[i]; one.away && !still[one.path] {
			one.told = one.sure || arrived && !one.late
		}
	}
	now := time.Now().Unix()
	type whom struct {
		by   string
		edit bool
	}
	tell, named, owners := map[whom][]string{}, map[string]bool{}, map[whom][]string{}
	var quiet []string
	next := map[string]string{} // who made what a file has now that the edit of another is gone
	for _, one := range lost {
		size, soon := c.Files[one.path].Size, now < c.Kept[one.path]
		again := c.names != nil && !one.gone && c.madeAnew(one, ev.Command)
		// Nobody can say that this command did it. To blame it could make its agent put the old
		// version back over what the other one has written since.
		unclear := one.far && (!one.back || one.lost)
		owner := strings.TrimPrefix(c.Files[one.path].By, nobody)
		_, here := c.Here[owner]
		switch {
		case still[one.path]:
			if one.gone {
				c.forget(one.path)
			}
			continue
		case one.temp && one.told:
			quiet = append(quiet, one.path)
		case unclear && owner != "" && owner != one.by && c.hears(owner) && (here || !one.gone) && one.told:
			next[one.path] = nobody
			to := whom{owner, !one.gone}
			owners[to] = append(owners[to], one.path)
		case unclear && one.edit && !one.gone && (owner != "" && c.hears(owner) || one.by == ""):
			quiet = append(quiet, one.path)
		case one.told && !shown && !again && (one.gone || one.most || one.edit || one.back || !soon):
			if one.edit {
				next[one.path] = one.by
			}
			to := whom{one.by, one.edit && !one.gone}
			tell[to] = append(tell[to], one.path)
			named[one.by] = named[one.by] || !one.near || one.back && !one.lost
		case one.edit && !one.told:
			quiet = append(quiet, one.path)
			continue
		case !soon || size <= small && (one.gone || one.told):
			quiet = append(quiet, one.path)
		default:
			if one.gone {
				c.forget(one.path)
			}
			continue
		}
		c.Kept[one.path] = max(c.Kept[one.path], now+3600) // it may be written over and over
		if size > small {
			c.Kept[one.path] = max(c.Kept[one.path], now+24*3600)
		}
	}
	record := func(paths []string, reason string) string {
		dir := c.setAside(paths, reason == "kept")
		if dir != "" {
			keep.Record(map[string]any{"via": "copies", "reason": reason, "path": c.Top, "all": paths[:min(len(paths), 20)], "copy": dir})
		}
		return dir
	}
	for to, paths := range tell {
		dir := record(paths, "kept")
		if dir == "" {
			continue
		}
		back := "To get it back: sh " + quoted(filepath.Join(dir, "restore"))
		text := fmt.Sprintf("this command deleted or overwrote work that Git does not hold, in %s: %s. It is kept for two weeks. %s", c.Top, sample(paths), back)
		switch {
		case to.edit: // the file has gone on, and what it has now can be wanted too
			text = fmt.Sprintf("this command undid work of somebody else that is not committed, in %s: %s. Their version is kept for two weeks in %s. To keep both changes, compare the two and make theirs again in the file as it is now. %s (that sets aside what came since)",
				c.Top, sample(paths), filepath.Join(dir, "files"), back)
		case to.by == "":
			text = strings.Replace(text, "this command", "something since the last command", 1)
			text = strings.Replace(text, back, "Another chat, a program or a person may have done this on purpose: put it back only if it was not meant. "+back, 1)
		}
		if to.by != "" && !named[to.by] {
			// The way back stays last: it is copied from here.
			text = strings.Replace(text, "this command", "while this command ran, something", 1)
			text = strings.Replace(text, back, "Nothing in the command names this work, so another chat or program may have done this on purpose: put it back only if your command did it. "+back, 1)
		}
		c.Tell = append(c.Tell, message{To: to.by, Look: to.edit, At: now, Text: "hov-guard: " + text})
	}
	for to, paths := range owners {
		dir := record(paths, "kept")
		if dir == "" {
			continue
		}
		back := "To get it back: sh " + quoted(filepath.Join(dir, "restore"))
		text := fmt.Sprintf("a file of yours that Git does not hold is gone, in %s: %s. No command names it, so another chat, a program or a person took it. It is kept for two weeks. If it was not meant to go, get it back. %s", c.Top, sample(paths), back)
		if to.edit {
			text = fmt.Sprintf("a change of yours that is not committed is gone from the file, in %s: %s. No command names it, so another chat, a program or a person took it out. If that was not meant, make it again in the file as it is now: your version is kept for two weeks in %s. %s (that puts the whole file back and sets aside what came since)",
				c.Top, sample(paths), filepath.Join(dir, "files"), back)
		}
		c.Tell = append(c.Tell, message{To: to.by, Own: true, Look: true, At: now, Text: "hov-guard: " + text})
	}
	record(quiet, "kept quietly")
	for path, by := range next {
		if has, ok := c.Files[path]; ok {
			has.By = by
			c.Files[path] = has
		}
	}
	for path, until := range c.Kept {
		if now >= until {
			delete(c.Kept, path)
		}
	}
}

var digits = regexp.MustCompile(`\d+`)

// madeAnew reports whether a file outside a checkout had just what the same command left in it
// when that had written over it before, as a report that is made every day has. What this command
// leaves is noted for the next time, in whatever session. A date in it may differ.
func (c *checkout) madeAnew(one loss, command string) bool {
	sum := func(path string) string {
		f, err := plain(path)
		if err != nil {
			return ""
		}
		defer f.Close()
		if info, err := f.Stat(); err != nil || info.Size() > backup {
			return ""
		}
		sum := sha256.New()
		for {
			if _, err := io.CopyN(sum, f, largest); err == io.EOF {
				return fmt.Sprintf("%x", sum.Sum(nil))
			} else if err != nil || time.Now().After(c.until) { // not known to be the same
				return ""
			}
		}
	}
	path := filepath.Join(c.Top, one.path)
	mark := filepath.Join(filepath.Dir(c.dir), fmt.Sprintf(".left-%x", sha256.Sum256([]byte(path+"\x00"+digits.ReplaceAllString(command, "0"))))[:30])
	left, _ := os.ReadFile(mark)
	again := len(left) > 0 && string(left) == sum(c.copyOf(one.path))
	if one.by == "" || one.far { // a person or an editor can have written it
		os.Remove(mark)
	} else {
		os.WriteFile(mark, []byte(sum(path)), 0o600)
	}
	return again
}

// whose gives the command that took a file: the one that has just run, or one that has not
// come back, when that is the one that names the file or the only one there is. ran is false
// when it was none, and named when the command has the file in it, or removes whatever is there.
func (c *checkout) whose(ev Event, path string, after bool) (took Event, ran, named bool) {
	file, folder := false, false
	if after {
		if file, folder = c.points(ev, path); file || folder && removing.MatchString(ev.Command) {
			return ev, true, true
		}
	}
	var others []Event
	var near *Event
	for _, one := range c.Busy {
		if one.By != ev.Session || !after { // some agents have no hook after a command
			others = append(others, Event{Session: one.By, Command: one.Command, Cwd: one.Cwd})
		}
	}
	for i, one := range others {
		file, folder := c.points(one, path)
		if file {
			return one, true, true
		}
		if folder && near == nil {
			near = &others[i]
		}
	}
	switch {
	case folder:
		return ev, true, true
	case near != nil:
		return *near, true, true
	case !after && len(others) == 1:
		return others[0], true, c.sweeps(others[0])
	}
	if !after {
		return Event{}, false, false // nobody knows of one that did
	}
	return ev, true, c.sweeps(ev)
}

// hears reports whether a message can reach an agent: Codex and agy can be set up with the hook
// before a command only.
func (c *checkout) hears(agent string) bool {
	_, ok := c.Hears[sessionOf(agent)]
	return ok
}

// sweeps reports a command that goes over the whole checkout without a name, or that removes it
// or a folder it is in.
func (c *checkout) sweeps(ev Event) bool {
	at := c.spots(ev)
	for _, one := range parts(filled(ev.Command)) {
		if len(one.words) > 1 && one.words[0] == "sudo" {
			one.words = one.words[1:]
		}
		if len(one.words) == 0 || one.words[0] != "rm" && one.words[0] != "shred" && one.words[0] != "trash" {
			continue
		}
		for _, word := range one.words[1:] { // "" for one with an expansion in it
			if word == "" {
				continue
			}
			word, from := atHome(word), at.in
			if filepath.IsAbs(word) {
				from = []string{"/"}
			} else if at.lost || word == "." {
				continue
			}
			for _, dir := range from { // cd ..; rm -rf shop
				if strings.HasPrefix(c.Top+"/", strings.TrimSuffix(filepath.Join(dir, word), "/")+"/") {
					return true
				}
			}
		}
	}
	return sweeps.MatchString(ev.Command) && !at.lost && (c.names != nil || at.inside(c.Top))
}

// likely reports whether a command that does not name a file can still be what changed it: it
// works in a folder that the file is in, and no other agent has a command running.
func (c *checkout) likely(ev Event, path string) bool {
	return !c.spots(ev).lost && c.spots(ev).over(filepath.Join(c.Top, path)) &&
		!slices.ContainsFunc(c.Busy, func(one run) bool { return one.By != ev.Session })
}

// points tells how a command names a file of the checkout: by its own name or by a folder it
// is in. A command on tries/two/src says nothing of tries/one/src.
func (c *checkout) points(ev Event, path string) (file, folder bool) {
	by := c.Files[path].By
	return c.spots(ev).has(c.Top, path, c.names != nil, by != "" && by == ev.Session)
}

func (c *checkout) spots(ev Event) *spots {
	key := ev.Cwd + "\x00" + ev.Command
	found := c.leads[key]
	if found == nil {
		found = spotsOf(ev.Command, ev.Cwd)
		if c.leads == nil {
			c.leads = map[string]*spots{}
		}
		c.leads[key] = found
	}
	return found
}

// spells reports a command that has the name of a file in it, or of a folder it is in, or a
// pattern for one that says more than its ending: draft-*.md, not *.md.
func (c *checkout) spells(command, path string) bool {
	for up := path; up != "."; up = filepath.Dir(up) {
		if names(command, filepath.Base(up)) {
			return true
		}
	}
	for _, pattern := range c.reading(command).patterns {
		for up := path; up != "."; up = filepath.Dir(up) {
			if ok, _ := filepath.Match(pattern, filepath.Base(up)); ok {
				return true
			}
		}
	}
	return false
}

var (
	// git reset --hard and the like say what they took and where it is, but not when they run
	// past the stand-in for git: under sudo or `env -i`, or by the full path.
	discards = regexp.MustCompile(`\bgit\b[^\n;|&]*\s(?:reset|checkout|restore|switch)\b`)
	// Other ways to put a committed file in place of the one with the edit: git show HEAD:a >a,
	// a fresh clone or worktree that is copied over this one, and a stash that is dropped.
	givesOut = regexp.MustCompile(`\bgit\b[^\n;|&]*[\s"'](?:show["',\s]+[^\n;|&]*:[^\s;|&]|cat-file\b|archive\b|checkout-index\b|read-tree\b|worktree\s+add\b|clone\b|apply\b|stash\s+(?:drop|clear)\b)|\bgit\b[^\n;|&]*\sdiff\b[^\n;&]*\|\s*patch\b`)
	// Work can be in a commit in other words, when a hook of the project writes it anew.
	commits  = regexp.MustCompile(`\bgit\b[^\n;|&]*\scommit\b`)
	sweeps   = regexp.MustCompile(`\b(?:rm|shred|trash)\b[^\n;|&]*\s["']?(?:\./?|(?:\./)?\*[^\s/]*)["']?(?:$|[\s;|&)])|\bfind\b[^\n|&]*\s-(?:delete\b|exec(?:dir)?\s+rm\b)|\bxargs\b[^\n;|&]*\brm\b`)
	removing = regexp.MustCompile(`\b(?:rm|rmdir|rmtree|rmSync|unlink|shred|truncate|trash|remove|removedirs|delete)\b`)
)

// meant reports a file the command names that a session made itself, or moved, or that is
// in a folder for throwaway work: it is kept, but there is nothing to tell. So is a file of
// its own that a formatter or a script wrote again.
func (c *checkout) meant(ev Event, path string, was known, one loss) bool {
	return c.mine(ev, path, was, one) || one.gone && c.moves(ev, path)
}

func (c *checkout) mine(ev Event, path string, was known, one loss) bool {
	own := was.By != "" && sessionOf(was.By) == sessionOf(ev.Session) && !one.edit && (!one.back || names(ev.Command, filepath.Base(path))) &&
		!(!one.gone && backups[strings.ToLower(filepath.Ext(path))] && c.replaces(ev, path, was))
	if !own {
		own, _ = scratch(c.Top)
	}
	said := c.reading(ev.Command)
	return own && (c.spells(ev.Command, path) || said.whole && removing.MatchString(ev.Command) || !one.gone && !one.most)
}

// replaces reports a command that writes a file outside a checkout anew, by its name, when nobody
// had touched it for a day.
func (c *checkout) replaces(ev Event, path string, was known) bool {
	return c.names != nil && c.came.Sub(time.Unix(0, was.Mtime)) >= 24*time.Hour && slices.Contains(ev.written(), filepath.Join(c.Top, path))
}

// another reports a binary file that is not the old one with more at its end. A SQLite file can
// also be the old one with other rows, and then most of it is where it was.
func (c *checkout) another(path string, is []byte) bool {
	was, err := os.ReadFile(c.copyOf(path))
	if err != nil || bytes.HasPrefix(is, was) {
		return false
	}
	if !bytes.HasPrefix(was, sqlite) || !bytes.HasPrefix(is, sqlite) {
		return true
	}
	const page = 4096
	all, same := 0, 0
	for at := 0; at < len(was); at += page {
		all++
		if end := min(at+page, len(was)); end <= len(is) && bytes.Equal(was[at:end], is[at:end]) {
			same++
		}
	}
	return same*2 < all
}

func (c *checkout) moves(ev Event, path string) bool {
	return slices.ContainsFunc(c.reading(ev.Command).moves(), func(text string) bool { return c.spells(text, path) || c.reading(text).whole })
}

// landing is the reading of a command with where it can have moved or copied something.
func (c *checkout) landing(ev Event) *reading {
	at := c.spots(ev)
	said := c.reading(ev.Command)
	if !said.landed {
		said.landed, said.sure, said.parts = true, !at.lost && !sendsOn.MatchString(ev.Command), parts(ev.Command)
		for _, one := range said.parts {
			if one.loose || len(one.words) == 0 {
				said.sure = said.sure && !one.loose
			} else if name := filepath.Base(one.words[0]); name == "mv" {
				said.sure = said.sure && !one.expands()
			} else if renames.MatchString(one.text) || name == "rename" || name == "wt-done.sh" || name == "wt-done" || name == "git" {
				said.sure = false
			}
		}
		said.land(words(ev.Command), append([]string{ev.Cwd, c.Top}, at.in...))
	}
	return said
}

// follow looks for a file that a command moved in the places it names. Two files moved to one
// name leave the last of them, and a folder can be deleted after the move. When it is in none,
// that is sure unless the place can be another one: its name is worked out, or what was moved is
// packed, sent on or changed.
func (c *checkout) follow(ev Event, one *loss) {
	path := one.path
	at, said := c.spots(ev), c.landing(ev)
	if thrownAway(said.parts, filepath.Join(c.Top, path), append([]string{ev.Cwd, c.Top}, at.in...)) {
		one.away, one.sure = true, true
		return
	}
	if time.Now().After(c.until) {
		one.away, one.late = true, true
		return
	}
	for _, dir := range said.dirs { // old/notes.txt, or old/a/notes.txt for data/a/notes.txt
		for rest, more := path, true; more; _, rest, more = strings.Cut(rest, "/") {
			if _, err := os.Lstat(filepath.Join(dir, rest)); err == nil {
				return
			}
		}
	}
	unsure := false
	same := func(files []string) bool { // they have its size
		return slices.ContainsFunc(files, func(file string) bool {
			is, sure := c.begins(file, path)
			unsure = unsure || !sure
			return is
		})
	}
	// One that is moved and then added to is the same file on the disk, which may also have given
	// its number to another.
	was := c.Files[path]
	if one.came = same(said.files[was.Size]) || same(said.list()[was.Size]) || was.Size > 0 && same([]string{said.byInode[was.Inode]}); one.came {
		return
	}
	if unsure {
		one.away, one.late = true, true
		return
	}
	one.away, one.late, one.sure = true, said.partly, said.sure && !said.partly && len(said.files) == 0
}

var (
	// takesNothing is a command that leaves other folders alone, whatever it is given.
	takesNothing = regexp.MustCompile(`^(?:cd|pushd|popd|mkdir|ls|echo|printf|pwd|true|:|test|\[|sleep|date|git (?:-C \S* )?(?:clone|fetch|pull|status|log|init|config|remote|branch|rev-parse)|(?:npm|pnpm|yarn|bun|uv|bundle|composer) (?:ci|i|install|sync)(?: -\S+)*$)(?: |$)`)
	// takesWhatItNames is one whose arguments say what it reads and writes.
	takesWhatItNames = regexp.MustCompile(`^(?:/\S*/)?(?:cp|mv|rm|cat|ln|chmod|chown|touch|diff|grep|head|tail|wc)$`)
)

func under(path, folder string) bool { return path == folder || strings.HasPrefix(path, folder+"/") }

// thrownAway reports a file that a command moved, alone or with a folder it was in, to a place
// that it spells out, and then deleted there, with nothing in between that can have used it. It is
// gone, whatever has come in its place: mv shop /tmp/old && git clone … shop && rm -rf /tmp/old
func thrownAway(all []part, file string, in []string) bool {
	var there []string // where it can be after the move
	for _, one := range all {
		if !one.loose && takesNothing.MatchString(strings.Join(one.words, " ")) {
			continue
		}
		if one.loose || len(one.words) == 0 || one.expands() || there != nil && !takesWhatItNames.MatchString(one.words[0]) {
			return false
		}
		var paths [][]string
		some := false // a pattern can name it too
		for _, word := range one.words[1:] {
			if strings.HasPrefix(word, "-") {
				some = some || strings.HasPrefix(word, "-t") || strings.HasPrefix(word, "--target")
				continue
			}
			if made := strings.IndexAny(word, "*?[{"); made >= 0 {
				word, some = word[:strings.LastIndex(word[:made], "/")+1]+".", true
			}
			var at []string
			for _, dir := range in {
				if filepath.IsAbs(word) {
					dir = "/"
				}
				at = append(at, filepath.Join(dir, word))
			}
			paths = append(paths, at)
		}
		name := filepath.Base(one.words[0])
		if there == nil {
			if name != "mv" || some || len(paths) < 2 {
				continue
			}
			for _, from := range paths[:len(paths)-1] {
				for dir, from := range from { // both names are read from one folder
					if to := paths[len(paths)-1][dir]; under(file, from) {
						rest := file[len(from):]
						there = append(there, to+rest, filepath.Join(to, filepath.Base(from))+rest)
					}
				}
			}
			continue
		}
		for _, path := range slices.Concat(paths...) {
			if !slices.ContainsFunc(there, func(at string) bool { return under(at, path) || under(path, at) }) {
				continue
			}
			return name == "rm" && !slices.ContainsFunc(there, func(at string) bool {
				_, err := os.Lstat(at)
				return err == nil
			})
		}
	}
	return false
}

var sendsOn = regexp.MustCompile(`\b(?:tar|zip|7z|gzip|bzip2|xz|zstd|rsync|scp|sftp|rclone|aws|gsutil|gcloud|curl|sed|perl|jq|convert|ffmpeg)\b`)

// reading is what there is to know of a command, or a part of one, for each file that went.
type reading struct {
	text     string
	patterns []string
	whole    bool // it names the checkout itself, not something in it
	taken    []string
	split    bool
	parts    []part
	landed   bool               // where it can have moved something is worked out:
	dirs     []string           // the folders it names, or that are in front of a pattern,
	files    map[int64][]string // the files it names, by size,
	inDirs   map[int64][]string // and those in the folders,
	partly   bool               // as far as they were looked through
	byInode  map[uint64]string  // all of these
	sure     bool               // and there are no others
}

// land finds what is there of the places that a command names.
func (r *reading) land(words, in []string) {
	r.files = map[int64][]string{}
	seen := map[string]bool{}
	for _, word := range words {
		made := strings.IndexAny(word, "*?[{$")
		if made >= 0 { // ../old-$f
			if word = word[:strings.LastIndex(word[:made], "/")+1]; word == "" {
				continue
			}
		}
		word = filepath.Clean(word)
		for _, dir := range in {
			to := word
			if !filepath.IsAbs(word) {
				to = filepath.Join(dir, word)
			}
			if seen[to] || len(seen) > 200 {
				continue
			}
			seen[to] = true
			switch info, err := os.Lstat(to); {
			case err != nil:
				if more, _ := filepath.Glob(to + ".*"); r.sure && len(more) > 0 {
					r.sure = false
				}
			case info.IsDir():
				r.dirs = append(r.dirs, to)
			case info.Mode().IsRegular():
				r.files[info.Size()] = append(r.files[info.Size()], to)
			}
		}
	}
}

// list gives the files right in those folders, for one that has a name worked out by now.
func (r *reading) list() map[int64][]string {
	if r.inDirs != nil {
		return r.inDirs
	}
	r.inDirs, r.byInode = map[int64][]string{}, map[uint64]string{}
	for _, names := range r.files {
		for _, name := range names {
			if now, _, err := look(name); err == nil {
				r.byInode[now.Inode] = name
			}
		}
	}
	left := 5000
	for _, dir := range r.dirs {
		entries, _ := os.ReadDir(dir)
		for _, entry := range entries {
			if left--; left < 0 {
				r.partly = true
				return r.inDirs
			}
			if info, err := entry.Info(); err == nil && info.Mode().IsRegular() {
				name := filepath.Join(dir, entry.Name())
				r.inDirs[info.Size()] = append(r.inDirs[info.Size()], name)
				_, inode := record(info)
				r.byInode[inode] = name
			}
		}
	}
	return r.inDirs
}

func (c *checkout) reading(text string) *reading {
	r := c.texts[text]
	if r == nil {
		r = &reading{text: text}
		for _, word := range words(text) {
			pattern := filepath.Base(word)
			if strings.ContainsAny(pattern, "*?[") && len(strings.Trim(strings.TrimSuffix(pattern, filepath.Ext(pattern)), "*?[].")) >= 2 {
				r.patterns = append(r.patterns, pattern)
			}
		}
		r.whole = slices.ContainsFunc(words(text), func(word string) bool { return filepath.Base(word) == filepath.Base(c.Top) })
		if c.texts == nil {
			c.texts = map[string]*reading{}
		}
		c.texts[text] = r
	}
	return r
}

func (r *reading) moves() []string {
	if !r.split {
		r.taken, r.split = moves(r.text), true
	}
	return r.taken
}

var madeUp = regexp.MustCompile(`(?:^|/)(?:(tmp[a-z0-9_]{8}|tmp\.[A-Za-z0-9]{6,12})|\.te?mp|\.wrangler/tmp)/`)

// passing reports whether a file is in a folder that a program makes for itself and removes: a
// tool's own, or one that Python's tempfile or mktemp made. Its files are kept, but that they
// went is not news. One named tmp can hold work.
func (c *checkout) passing(path string) bool {
	for _, at := range madeUp.FindAllStringSubmatchIndex(path, -1) {
		if at[2] < 0 {
			return true
		}
		// These two let nobody but the user in, unlike the mkdir of a person's tmpresearch.
		if made, err := os.Stat(filepath.Join(c.dir, "files", path[:at[3]])); err == nil && made.Mode().Perm()&0o077 == 0 {
			return true
		}
	}
	return false
}

// journalOf gives the SQLite database that a file belongs to. SQLite removes the file when
// it has written what is in it to the database.
func journalOf(path string) (main string, ok bool) {
	if main, ok = strings.CutSuffix(path, "-wal"); !ok {
		main, ok = strings.CutSuffix(path, "-journal")
	}
	return main, ok
}

// names reports whether a command has a name in it as a word of its own.
func names(command, name string) bool {
	part := func(at int) bool {
		return at >= 0 && at < len(command) && (command[at] == '_' || command[at] == '-' || command[at] >= '0' && command[at] <= '9' || command[at]|32 >= 'a' && command[at]|32 <= 'z')
	}
	for from := 0; ; {
		at := strings.Index(command[from:], name)
		if at < 0 || name == "" {
			return false
		}
		at += from
		if !part(at-1) && !part(at+len(name)) {
			return true
		}
		from = at + 1
	}
}

var destroys = regexp.MustCompile(`(?i)(?:\b|_)(?:delete|drop|truncate|reset|wipe|destroy|clear|purge|flush|refresh|fresh|clean|down|rm)(?:\b|_)`)

// erased reports a file that has lost most of what its copy has. sure is false for a
// database or another binary file that merely changed.
func erased(was, is []byte, command string, after bool) (took, sure bool) {
	if len(bytes.TrimSpace(was)) == 0 {
		return false, false
	}
	if bytes.IndexByte(was, 0) >= 0 {
		if bytes.Equal(was, is) {
			return false, false
		}
		return true, len(is) < len(was)/2 || after && (destroys.MatchString(command) || emptied(was, is))
	}
	lines := without(was, nil)
	return len(without(was, is))*2 > len(lines), true
}

// emptied reports a SQLite file whose rows hold less than half of what they did. The file does
// not shrink when rows go, and still has their text here and there.
func emptied(was, is []byte) bool {
	return inRows(is)*2 < inRows(was)
}

var sqlite = []byte("SQLite format 3\x00")

// inRows adds up what the rows in a SQLite file hold: the cells of its table leaves, for the
// pages that are in use. https://www.sqlite.org/fileformat2.html
func inRows(db []byte) (held uint64) {
	if len(db) < 512 || !bytes.HasPrefix(db, sqlite) {
		return 0
	}
	at := binary.BigEndian
	size := int(at.Uint16(db[16:]))
	if size == 1 {
		size = 1 << 16
	}
	if size < 512 {
		return 0
	}
	page := func(number uint32) []byte {
		if from := (int(number) - 1) * size; number > 0 && from+size <= len(db) {
			return db[from : from+size]
		}
		return nil
	}
	free := map[uint32]bool{}
	for trunk := at.Uint32(db[32:]); !free[trunk]; {
		is := page(trunk)
		if is == nil {
			break
		}
		free[trunk] = true
		for i := 0; i < int(min(at.Uint32(is[4:]), uint32(size/4-2))); i++ {
			free[at.Uint32(is[8+4*i:])] = true
		}
		trunk = at.Uint32(is)
	}
	for number := uint32(1); ; number++ {
		is := page(number)
		if is == nil {
			return held
		}
		if number == 1 {
			continue // the names of the tables
		}
		if free[number] || is[0] != 0x0d {
			continue
		}
		for i := 0; i < int(at.Uint16(is[3:])) && 10+2*i <= size; i++ {
			if cell := int(at.Uint16(is[8+2*i:])); cell < size {
				held += varint(is[cell:])
			}
		}
	}
}

// varint is a number as SQLite writes it: seven bits a byte, the high ones first.
func varint(from []byte) (n uint64) {
	for _, b := range from[:min(len(from), 8)] {
		if n = n<<7 | uint64(b&0x7f); b < 0x80 {
			break
		}
	}
	return n
}

// undone reports an edit that is not committed and that a file has lost: lines that it had added
// are gone, or lines that it had taken out are back. sure is false when somebody went on with the
// edit: the lines that came instead share words with those that are gone, or are about as many.
// When some of it can be this agent's own, sure takes more than half of it.
func (c *checkout) undone(path string, was, held, is []byte, alone bool) (lost, sure bool) {
	added, removed := without(was, held), without(held, was)
	from := c.moved()
	if from != "" {
		old, _ := c.git(c.Top, "", "cat-file", "blob", from+":"+path)
		added = without([]byte(strings.Join(added, "\n")), []byte(old)) // the others went with the new commit
	}
	left := without([]byte(strings.Join(added, "\n")), is)
	back := len(removed) - len(without([]byte(strings.Join(removed, "\n")), is))
	instead := without(is, was)
	took, came := vocabulary(left), vocabulary(instead)
	same := 0
	for word := range took {
		if came[word] {
			same++
		}
	}
	lines := len(left) + back
	most := lines*2 > len(added)+len(removed)
	sure = len(left) > 0 && (alone && same == 0 || len(instead)*2 <= len(left) && same*2 <= len(took)) ||
		back > 0 && (len(left) > 0 || len(added) == 0) && from == ""
	sure = sure && (alone || lines > 2 && most)
	return sure || most || len(left)*2 > len(added) || bytes.Equal(is, held), sure
}

// moved gives the commit that was checked out at the last listing, when it is another one now:
// no command has put the lines in the file back that the new one brought.
func (c *checkout) moved() string {
	if c.from == nil {
		out, _ := c.git(c.Top, "", "rev-parse", "HEAD", fmt.Sprintf("HEAD@{%d}", c.Seen/int64(time.Second)-1))
		from := "unknown"
		if at := strings.Fields(out); len(at) == 2 && at[0] == at[1] {
			from = ""
		} else if len(at) == 2 {
			from = at[1]
		}
		c.from = &from
	}
	return *c.from
}

func vocabulary(lines []string) map[string]bool {
	have := map[string]bool{}
	for _, word := range strings.FieldsFunc(strings.Join(lines, "\n"), func(r rune) bool {
		return !unicode.IsLetter(r) && !unicode.IsDigit(r) && r != '_'
	}) {
		have[word] = true
	}
	return have
}

// plainEnds gives a text the line ends that Git keeps it with.
func plainEnds(text []byte) []byte { return bytes.ReplaceAll(text, []byte("\r\n"), []byte("\n")) }

// committed gives what the last commit has of these files, and of the edited ones that have
// changed since they were copied.
func (c *checkout) committed(also ...string) map[string][]byte {
	last := map[string][]byte{}
	paths := also
	for path, was := range c.Files {
		if now, _, err := look(filepath.Join(c.Top, path)); was.Edit && (err != nil || !was.same(now)) && !slices.Contains(also, path) {
			paths = append(paths, path)
		}
	}
	ask := func(paths []string, how string) string {
		out, _ := c.git(c.Top, "HEAD:"+strings.Join(paths, "\nHEAD:")+"\n", "cat-file", how+"=%(objectsize)")
		return out
	}
	sizes := strings.Split(ask(paths, "--batch-check"), "\n")
	fit := slices.DeleteFunc(slices.Clone(paths), func(path string) bool {
		at := slices.Index(paths, path)
		size, err := strconv.Atoi(sizes[min(at, len(sizes)-1)])
		return err != nil || size > largest
	})
	if len(fit) == 0 {
		return last
	}
	out := ask(fit, "--batch")
	for _, path := range fit {
		head, rest, _ := strings.Cut(out, "\n")
		size, err := strconv.Atoi(head)
		if err != nil || size >= len(rest) {
			break // it was cut short
		}
		last[path], out = []byte(rest[:size]), rest[size+1:]
	}
	return last
}

// without gives the lines of text that other does not have, whatever the space around them.
func without(text, other []byte) (lines []string) {
	have := map[string]bool{"": true}
	for line := range strings.SplitSeq(string(other), "\n") {
		have[strings.Map(letter, line)] = true
	}
	for line := range strings.SplitSeq(string(text), "\n") {
		if !have[strings.Map(letter, line)] {
			lines = append(lines, line)
		}
	}
	return lines
}

// letter drops what a formatter changes in a line.
func letter(r rune) rune {
	if unicode.IsSpace(r) || strings.ContainsRune("\"'`,;()", r) {
		return -1
	}
	return r
}

// read takes a file of the checkout, unless it is no plain file by now or has grown large.
func read(path string) ([]byte, error) {
	f, err := plain(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	return io.ReadAll(io.LimitReader(f, largest+1))
}

func plain(path string) (*os.File, error) {
	f, err := os.OpenFile(path, os.O_RDONLY|plainly|atOnce, 0)
	if err != nil {
		return nil, err
	}
	if info, err := f.Stat(); err != nil || !info.Mode().IsRegular() {
		f.Close()
		return nil, errors.New("not a plain file")
	}
	return f, nil
}

// begins reports whether a file begins with all that the copy of a path has. sure is false when
// they are large and the time is over.
func (c *checkout) begins(file, path string) (is, sure bool) {
	f, err := plain(file)
	if err != nil {
		return false, true
	}
	defer f.Close()
	was, err := os.Open(c.copyOf(path))
	if err != nil {
		return false, true
	}
	defer was.Close()
	now, err := f.Stat()
	if before, failed := was.Stat(); err != nil || failed != nil || now.Size() < before.Size() {
		return false, true
	}
	here, there := make([]byte, 1<<20), make([]byte, 1<<20)
	for done := 0; ; done += len(there) {
		if done > largest && time.Now().After(c.until) {
			return false, false
		}
		n, err := io.ReadFull(was, there)
		if n > 0 {
			if _, err := io.ReadFull(f, here[:n]); err != nil || !bytes.Equal(here[:n], there[:n]) {
				return false, true
			}
		}
		if err != nil {
			return err == io.EOF || err == io.ErrUnexpectedEOF, true
		}
	}
}

// atMost is how large a file may be to be copied. Who deletes a large one mostly wants the room,
// and who writes over an old one can want it back.
func (c *checkout) atMost(path string) int64 {
	if c.over[path] {
		return backup
	}
	return largest
}

// held reports the versions that are still to be had: Git leads to the content, as after a
// commit or a stash, or the checkout a worktree belongs to has the same file.
func (c *checkout) held(lost []loss) map[string]bool {
	have, absent := map[string]bool{}, map[string]bool{}
	if c.names != nil {
		return have
	}
	for _, one := range lost {
		absent[one.path] = one.gone
	}
	var ask []string
	var plain [][]byte // the same with the line ends that Git keeps, when they differ
	var paths strings.Builder
	for _, one := range lost {
		was, err := os.ReadFile(c.copyOf(one.path))
		if err != nil {
			continue
		}
		if c.Main != "" {
			if is, err := read(filepath.Join(c.Main, one.path)); err == nil && bytes.Equal(was, is) {
				have[one.path] = true
				continue
			}
		}
		ask = append(ask, one.path)
		paths.WriteString(c.copyOf(one.path) + "\n")
		plain = append(plain, plainEnds(was))
	}
	at := c.Top
	if _, err := os.Stat(at); err != nil {
		at = c.Main
	}
	if len(ask) == 0 || at == "" {
		return have
	}
	lines := func(input string, args ...string) []string {
		out, err := c.git(at, input, args...)
		if err != nil || out == "" {
			return nil
		}
		return strings.Split(strings.TrimSuffix(out, "\n"), "\n")
	}
	ids := lines(paths.String(), "hash-object", "--no-filters", "--stdin-paths")
	if len(ids) == len(ask) {
		for i, text := range plain {
			if id := blob(text, len(ids[i])); id != ids[i] {
				ask, ids = append(ask, ask[i]), append(ids, id)
			}
		}
	}
	found := lines(strings.Join(ids, "\n")+"\n", "cat-file", "--batch-check")
	if len(ids) != len(ask) || len(found) != len(ask) {
		return have
	}
	// Git still has what was only ever staged, but nothing leads to it, and it goes with the
	// next clean-up.
	left := map[string][]string{} // paths by their content
	for i, line := range found {
		if strings.Contains(line, " blob ") {
			left[ids[i]] = append(left[ids[i]], ask[i])
		}
	}
	take := func(id string) {
		for _, path := range left[id] {
			have[path] = true
		}
		delete(left, id)
	}
	if len(left) == 0 {
		return have
	}
	for _, line := range lines("", "ls-files", "-s") {
		if part := strings.Fields(line); len(part) > 1 {
			// A file that is gone and was only staged would be missing from what comes back.
			gone := slices.DeleteFunc(slices.Clone(left[part[1]]), func(path string) bool { return !absent[path] })
			take(part[1])
			for _, path := range gone {
				delete(have, path)
				left[part[1]] = append(left[part[1]], path)
			}
		}
	}
	if len(left) == 0 {
		return have
	}
	stashes := lines("", "log", "-g", "-n", "10", "--format=%H", "refs/stash", "--")
	from := append(lines("", "log", "-g", "-n", "20", "--format=%H", "HEAD", "--"), stashes...)
	for _, stash := range stashes {
		from = append(from, stash+"^3") // its untracked files
	}
	from = append(from, lines("", "for-each-ref", "--count=30", "--sort=-committerdate", "--format=%(objectname)")...)
	slices.Sort(from)
	var where strings.Builder
	for _, commit := range slices.Compact(from) {
		for _, paths := range left {
			for _, path := range paths {
				where.WriteString(commit + ":" + path + "\n")
			}
		}
	}
	for _, line := range lines(where.String(), "cat-file", "--batch-check") {
		if id, _, ok := strings.Cut(line, " blob "); ok {
			take(id)
		}
	}
	return have
}

// blob is the name that Git gives a text, of that length.
func blob(text []byte, length int) string {
	sum := sha1.New()
	if length > 2*sha1.Size {
		sum = sha256.New()
	}
	fmt.Fprintf(sum, "blob %d\x00%s", len(text), text)
	return hex.EncodeToString(sum.Sum(nil))
}

// alsoAt adds what is in the checkout under another name: moved there, or copied before the
// file was emptied, as when a log is rotated.
func (c *checkout) alsoAt(ev Event, lost []loss, held map[string]bool) {
	sizes := map[int64][]string{}
	for _, one := range lost {
		if !one.told && !one.away || held[one.path] {
			continue
		}
		was := c.Files[one.path]
		for _, packed := range []string{".gz", ".bz2", ".xz", ".zst"} {
			if now, _, err := look(filepath.Join(c.Top, one.path+packed)); err == nil && now.Size > 0 && now.Ctime >= was.Ctime {
				held[one.path] = true
			}
		}
		sizes[was.Size] = append(sizes[was.Size], one.path)
	}
	if len(sizes) == 0 {
		return
	}
	if c.names != nil { // or in a folder that the command names: mv a.sql old/ && pg_dump shop >a.sql
		said := c.landing(ev)
		for size, paths := range sizes {
			for _, path := range paths {
				held[path] = held[path] || slices.ContainsFunc(slices.Concat(said.files[size], said.list()[size]), func(file string) bool {
					if out, _ := scratch(file); out || rebuilt(file) || file == filepath.Join(c.Top, path) {
						return false
					}
					is, _ := c.begins(file, path)
					return is
				})
			}
		}
	}
	start := time.Now()
	same, known := map[[sha256.Size]byte][]string{}, map[int64]bool{} // the lost ones by content, a size at a time
	var files []listedFile
	if c.names == nil {
		files, _, _ = c.list()
	} else { // a copy beside it: cp a.conf a.conf.bak
		looked := map[string]bool{}
		for _, one := range lost {
			if dir := filepath.Dir(one.path); !looked[dir] && len(looked) < 20 {
				looked[dir] = true
				entries, _ := os.ReadDir(filepath.Join(c.Top, dir))
				for _, entry := range entries[:min(len(entries), 5000)] {
					files = append(files, listedFile{path: filepath.Join(dir, entry.Name())})
				}
			}
		}
	}
	for _, file := range files {
		now, info, err := look(filepath.Join(c.Top, file.path))
		if err != nil || !info.Mode().IsRegular() || len(sizes[now.Size]) == 0 {
			continue
		}
		if time.Since(start) > working || time.Now().After(c.until) {
			return
		}
		if now.Size > largest {
			for _, path := range sizes[now.Size] {
				if path != file.path && !held[path] {
					held[path], _ = c.begins(filepath.Join(c.Top, file.path), path)
				}
			}
			continue
		}
		is, err := read(filepath.Join(c.Top, file.path))
		if err != nil {
			continue
		}
		if !known[now.Size] {
			known[now.Size] = true
			for _, path := range sizes[now.Size] {
				if was, err := os.ReadFile(c.copyOf(path)); err == nil {
					sum := sha256.Sum256(was)
					same[sum] = append(same[sum], path)
				}
			}
		}
		for _, path := range same[sha256.Sum256(is)] {
			held[path] = held[path] || path != file.path
		}
	}
}

// setAside moves copies to a folder of their own with a way back, and returns it.
func (c *checkout) setAside(paths []string, told bool) string {
	if len(paths) == 0 {
		return ""
	}
	dir := filepath.Join(c.dir, "taken", fmt.Sprintf("%s-%d", time.Now().Format("20060102-150405.000"), os.Getpid()))
	if !told {
		dir += "-quiet"
	}
	moved, made := 0, map[string]bool{}
	for _, path := range paths {
		to := filepath.Join(dir, "files")
		if folders(filepath.Join(c.dir, "files"), to, path, made) == nil && os.Rename(c.copyOf(path), filepath.Join(to, path)) == nil {
			moved++
		}
		was := c.Files[path]
		delete(c.Files, path)
		if now, info, err := look(filepath.Join(c.Top, path)); err == nil {
			c.Files[path] = known{By: was.By, Edit: was.Edit} // the next copy is still by the same session
			if info.Mode().IsRegular() && now.Size > 0 && now.Size <= largest && room(c.dir, now.Size) == nil {
				now.By, now.Edit = was.By, was.Edit
				c.take(path, now, info.Mode().Perm())
			}
		}
	}
	if moved == 0 || script(dir, c.Top, c.Link) != nil {
		return ""
	}
	return dir
}

func (c *checkout) forget(path string) {
	os.Remove(c.copyOf(path))
	delete(c.Files, path)
}

// folders makes the folders of a file again below another one, with their permissions, for
// the way back to give to one that it has to make. made: those that are there already.
func folders(from, to, path string, made map[string]bool) error {
	if made[filepath.Dir(path)] {
		return nil
	}
	if err := os.MkdirAll(filepath.Dir(to), 0o700); err != nil {
		return err
	}
	at := "."
	for _, part := range append([]string{"."}, strings.Split(filepath.Dir(path), "/")...) {
		at = filepath.Join(at, part)
		err := os.Mkdir(filepath.Join(to, at), 0o700)
		if err != nil && !errors.Is(err, fs.ErrExist) {
			return err
		}
		if info, err := os.Stat(filepath.Join(from, at)); err == nil {
			os.Chmod(filepath.Join(to, at), info.Mode().Perm()|0o700)
		}
	}
	made[filepath.Dir(path)] = true
	return nil
}

// script writes the way back. It is a file of its own, for an agent or a person to read, and
// it works when this program is gone. link: the folder was one by a link; else a link in its
// place, or in that of a folder in it, leads somewhere else.
func script(dir, top string, link bool) error {
	instead := `if [ -L "$top" ]; then mkdir -p "$instead" && mv "$top" "$instead/link" || exit 1; fi
`
	if link {
		instead = ""
	}
	text := fmt.Sprintf(`#!/bin/sh
# Puts back the files beside this script. What stands in the place of one is moved to a
# folder beside this file first, unless it is the same. Fails when one could not be put back.
# Names what was set aside before.
umask 077
kept=%s
export top=%s instead="$kept/replaced-$$"
%scd "$kept/files" && find . -type f -exec sh -c '
  bad=0
  aside() {
    mkdir -p "$instead/$1" && rmdir "$instead/$1" && mv "$top/$1" "$instead/$1" && echo "moved what was there to $instead/$1"
  }
  folder() {
    mode=$(stat -c %%a "./$1" 2>/dev/null || stat -f %%Lp "./$1")
    mkdir -p "$top/$1" && chmod "${mode:-700}" "$top/$1"
  }
  for file; do
    file=${file#./}
    if cmp -s "./$file" "$top/$file"; then continue; fi
    [ -d "$top" ] || folder .
    at= rest=$file
    while [ "$rest" != "${rest#*/}" ]; do
      at=$at${rest%%%%/*} rest=${rest#*/}
      if [ -L "$top/$at" ] || { [ -e "$top/$at" ] && [ ! -d "$top/$at" ]; }; then aside "$at"; fi
      [ -L "$top/$at" ] || [ -d "$top/$at" ] || folder "$at"
      if [ -L "$top/$at" ] || [ ! -d "$top/$at" ]; then
        echo "not put back: $top/$file" >&2
        bad=1
        continue 2
      fi
      at=$at/
    done
    if [ -e "$top/$file" ] || [ -L "$top/$file" ]; then aside "$file" || { bad=1; continue; }; fi
    if cp -p "./$file" "$top/$file"; then
      echo "put back $top/$file"
    else
      bad=1
    fi
  done
  exit $bad' sh {} +
bad=$?
n=0 all=$(ls -r "$kept/taken" 2>/dev/null)
[ -z "$all" ] || echo "set aside earlier:"
for one in $(echo "$all" | grep -v quiet) $(echo "$all" | grep quiet); do
  cd "$kept/taken/$one/files" 2>/dev/null || continue
  if [ $((n += 1)) -gt 9 ]; then echo "  and more in $kept/taken"; break; fi
  printf '  %%s: sh %%s\n' "$(find . -type f | sort | head -n 5 | cut -c 3- | paste -s -d ' ' -)" %s"$one/restore'"
done
cd "$kept" && for one in commits-*/restore taken/*-commits/restore taken/*-commits-quiet/restore; do
  [ ! -f "$one" ] || printf 'if the Git repository lost commits: sh %%s\n' %s"$one'"
done
exit $bad
`, quoted(dir), quoted(top), instead, quoted(strings.TrimSuffix(quoted(dir+"/taken/"), "'")), quoted(strings.TrimSuffix(quoted(dir+"/"), "'")))
	return os.WriteFile(filepath.Join(dir, "restore"), []byte(text), 0o700)
}

// copy brings the copies up to date with what no commit holds.
func (c *checkout) copy(store, session string) {
	start := time.Now()
	if info, err := os.Lstat(c.Top); err == nil {
		c.Link = info.Mode()&fs.ModeSymlink != 0
	}
	var files []listedFile
	ok, whole := false, false
	// A listing that another hook began while this one waited for it has all that this one would find,
	// unless that hook left something, or the clock has been set back since.
	if c.names != nil || c.Left || c.Seen < c.came.UnixNano() || c.Seen > time.Now().UnixNano() {
		files, ok, whole = c.list()
	}
	// On a busy machine that takes a while, and others go on. What a file has lost since settle
	// looked is only in its copy, which is not to go before the two have been compared.
	c.settle(Event{Session: session}, false)
	if !whole { // the files known already count too
		listed := map[string]bool{}
		for _, file := range files {
			listed[file.path] = true
		}
		for path := range c.Files {
			if !listed[path] {
				files = append(files, listedFile{path: path})
			}
		}
	}
	type fresh struct {
		listedFile
		now  known
		info fs.FileInfo
		turn int
	}
	var all []fresh
	wanted := map[string]bool{}
	for _, file := range files {
		now, info, err := look(filepath.Join(c.Top, file.path))
		if err != nil || !info.Mode().IsRegular() || info.Size() > c.atMost(file.path) || info.Size() == 0 || wanted[file.path] {
			continue
		}
		wanted[file.path] = true
		all = append(all, fresh{listedFile: file, now: now, info: info})
	}
	if whole && c.names == nil {
		for path := range c.Files {
			if wanted[path] {
				continue
			}
			// Committed by now, or too large, or it has just changed and the next settle looks at it.
			now, _, err := look(filepath.Join(c.Top, path))
			if !c.compared(path, now) && (err != nil || !c.Files[path].same(now)) {
				continue
			}
			c.forget(path)
		}
	}
	// Edits first. Then one of each kind of file in each folder, the smallest: a key or a note
	// comes before the thousand records of a cache.
	sort.Slice(all, func(i, j int) bool {
		a, b := all[i], all[j]
		return a.now.Size < b.now.Size || a.now.Size == b.now.Size && a.path < b.path
	})
	turns := map[string]int{}
	for i, one := range all {
		if !one.edited {
			kind := filepath.Dir(one.path) + "\x00" + filepath.Ext(one.path)
			turns[kind]++
			all[i].turn = turns[kind]
		}
	}
	sort.SliceStable(all, func(i, j int) bool { return all[i].turn < all[j].turn })
	var added int64
	limit, count := int64(together), 0
	if c.names != nil {
		limit = outside
	}
	began, made := c.began(store, session), map[string]bool{}
	left := !whole
	var over int64 // the old files that are written over do not take the room of those that are deleted
	for _, one := range all {
		was, had := c.Files[one.path]
		used, limit := &c.bytes, limit
		if c.over[one.path] {
			used, limit = &over, backup
		}
		if count == most || *used+one.now.Size > limit {
			if had {
				c.forget(one.path)
			}
			continue
		}
		if had && was.same(one.now) {
			*used += was.Size
			count++
			continue
		}
		late := was.Size > 0 && !c.compared(one.path, one.now)
		if late || time.Since(start) > working || time.Now().After(c.until) || room(store, one.now.Size) != nil {
			if had {
				*used += was.Size
				count++
			}
			left = left || !had
			continue
		}
		one.now.By, one.now.Edit = was.By, one.edited || !ok && was.Edit
		switch {
		case had && c.Seen > 0 && one.now.Ctime > c.Seen-int64(tick) && was.By != "":
			if by := c.maker(one.path, one.now.Ctime, session); by != "" {
				one.now.By = both(was.By, by) // now there is work of both in it
			}
		case had:
		case c.names != nil:
			if one.now.Ctime >= began || min(one.now.Ctime, one.now.Mtime) >= began-int64(early) {
				one.now.By = session
			}
		case c.Seen > 0 && one.now.Ctime > c.Seen-int64(tick):
			one.now.By = c.maker(one.path, one.now.Ctime, session)
		}
		if folders(c.Top, filepath.Join(c.dir, "files"), one.path, made) != nil || !c.take(one.path, one.now, one.info.Mode().Perm()) {
			left = left || !had
			continue
		}
		*used += one.now.Size
		count++
		added += one.now.Size
	}
	if ok {
		c.Seen, c.Did, c.Left = start.UnixNano(), nil, left
	}
	if added > 0 {
		c.copied(store, added)
	}
}

// copied notes how much was, and writes the way back.
func (c *checkout) copied(store string, size int64) {
	grown(store, size)
	if script(c.dir, c.Top, c.Link) != nil {
		os.Remove(filepath.Join(c.dir, "restore"))
	}
}

// take copies a file as it is now. The copy there is stays when the file is being written.
func (c *checkout) take(path string, now known, mode fs.FileMode) bool {
	next := filepath.Join(c.dir, "next")
	if copyFile(filepath.Join(c.Top, path), next, mode, now.Size, c.until) != nil {
		return false
	}
	if again, _, err := look(filepath.Join(c.Top, path)); err != nil || !again.same(now) || os.Rename(next, c.copyOf(path)) != nil {
		os.Remove(next)
		return false
	}
	c.Files[path] = now
	return true
}

// The time of a file can be this much behind the clock.
const tick = 20 * time.Millisecond

// maker gives the agent that made a file at that time: the one whose command was running, or
// the only one that works here. With several it is "" when nobody can say. A time of 0 is any
// time since the files were last copied.
func (c *checkout) maker(path string, at int64, agent string) string {
	var ran, near, named []string
	for _, one := range append(slices.Clone(c.Did), c.Busy...) {
		if at > 0 && (at < one.From-int64(tick) || one.To > 0 && at > one.To) {
			continue
		}
		ran = append(ran, one.By)
		// The way back is a script of the store, which names no file.
		if file, folder := c.points(Event{Command: one.Command, Cwd: one.Cwd}, path); file || strings.Contains(one.Command, filepath.Join(c.dir, "taken")+"/") {
			named = append(named, one.By)
		} else if folder {
			near = append(near, one.By)
		}
	}
	of := func(agents []string) string {
		all := agents[0]
		for _, one := range agents {
			all = both(all, one)
		}
		return all
	}
	for _, agents := range [][]string{named, near, ran} {
		if len(agents) > 0 && (of(agents) != "" || len(agents) == len(ran)) {
			return of(agents)
		}
	}
	for other := range c.Here {
		agent = both(agent, other)
	}
	return agent
}

// began is when a session's first command ran. Outside a checkout, what has changed since then
// is taken to be its own, and so is what was written a little earlier: an agent can write a
// file before it runs anything. One that only came there then, by a move or out of an archive,
// is not.
func (c *checkout) began(store, session string) int64 {
	if c.names == nil {
		return 0
	}
	info, err := os.Lstat(firstOf(store, session))
	if err != nil {
		return time.Now().UnixNano()
	}
	return info.ModTime().UnixNano()
}

func firstOf(store, session string) string {
	return filepath.Join(store, fmt.Sprintf(".first-%x", sha256.Sum256([]byte(sessionOf(session))))[:30])
}

// unusable says, once an hour, why there are no copies at all.
func unusable(why error) string {
	dir := keep.State()
	if errors.Is(why, errOff) || dir == "" {
		return ""
	}
	mark := filepath.Join(dir, "no-copies")
	if info, err := os.Stat(mark); err == nil && time.Since(info.ModTime()) < time.Hour || os.MkdirAll(dir, 0o700) != nil ||
		os.WriteFile(mark, nil, 0o600) != nil || os.Chtimes(mark, time.Now(), time.Now()) != nil {
		return ""
	}
	keep.Record(map[string]any{"via": "copies", "reason": "no folder for them", "error": why.Error()})
	return fmt.Sprintf("hov-guard: files that Git does not hold are not copied before a command: %v. Tell the person you work for: with that folder moved away there will be copies again.", why)
}

// short says, once an hour, that the disk is too full for copies.
func short(store string) []string {
	mark := filepath.Join(store, ".full")
	if info, err := os.Stat(mark); err != nil || time.Since(info.ModTime()) < time.Hour || os.Chtimes(mark, time.Now(), time.Now()) != nil {
		return nil
	}
	keep.Record(map[string]any{"via": "copies", "reason": "disk full", "path": store})
	return []string{fmt.Sprintf("hov-guard: less than %d MB is free on the disk with %s, so files that Git does not hold are not copied before a command until there is more. Copies made before are still there.", spareDisk>>20, store)}
}

// Folders and files a build, an install or a system makes again. Also in package git, as
// what a clean may take.
var remade = func() map[string]bool {
	names := map[string]bool{}
	for _, name := range strings.Fields(`node_modules __pycache__ .pytest_cache .mypy_cache .ruff_cache .turbo .next .astro .vite .velite
		.svelte-kit .nuxt .parcel-cache .eslintcache dist build target coverage .coverage htmlcov .tox .venv venv next-env.d.ts .DS_Store`) {
		names[name] = true
	}
	return names
}()

func rebuilt(path string) bool {
	for _, part := range strings.Split(path, "/") {
		if remade[part] || strings.HasSuffix(part, ".egg-info") {
			return true
		}
	}
	switch filepath.Ext(path) {
	case ".pyc", ".tsbuildinfo", ".pid":
		return true
	}
	return strings.HasSuffix(path, "-shm") // SQLite's, of no use without the program that made it
}

type listedFile struct {
	path   string
	edited bool // Git has another version of it
}

// list names the files of the checkout that are in no commit as they are now. ok is false
// when Git cannot say, or not in time; whole is false when some may be missing.
func (c *checkout) list() (files []listedFile, ok, whole bool) {
	start := time.Now()
	whole = true
	walk := func(from string) {
		budget := 5 * most
		filepath.WalkDir(from, func(at string, d fs.DirEntry, err error) error {
			if budget--; budget < 0 || time.Since(start) > listing {
				whole = false
				return fs.SkipAll
			}
			if err != nil {
				return nil
			}
			if d.IsDir() {
				if isCheckout(at) || at != from && rebuilt(d.Name()) {
					return fs.SkipDir
				}
				return nil
			}
			if path, err := filepath.Rel(c.Top, at); err == nil && d.Type().IsRegular() && !rebuilt(path) && !strings.Contains(path, "\n") {
				files = append(files, listedFile{path: path})
			}
			return nil
		})
	}
	for _, name := range c.names {
		walk(filepath.Join(c.Top, name))
	}
	if c.names != nil {
		return files, true, whole
	}
	if start.Unix() < c.Slow {
		return nil, false, false
	}
	c.Main = mainOf(c.Top)
	out, err := c.git(c.Top, "", "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--ignored=matching", "--ignore-submodules=all")
	if err != nil {
		if time.Since(start) >= listing {
			c.Rest = min(max(2*c.Rest, pause), rest)
			c.Slow = time.Now().Add(c.Rest).Unix()
		}
		return nil, false, false
	}
	c.Rest = 0
	for _, entry := range strings.Split(out, "\x00") {
		if len(entry) < 4 || strings.Contains(entry, "\n") {
			continue
		}
		state, path := entry[:2], entry[3:]
		edited := state != "!!" && state != "??"
		switch {
		case !edited && rebuilt(path):
		case !strings.HasSuffix(path, "/"):
			files = append(files, listedFile{path: path, edited: edited})
		case state == "!!": // else it is a repository of its own
			walk(filepath.Join(c.Top, path))
		}
	}
	return files, true, whole
}

// mainOf is the checkout that top is a worktree of, or nothing.
func mainOf(top string) string {
	text, err := read(filepath.Join(top, ".git"))
	if err != nil {
		return ""
	}
	dir := strings.TrimSpace(strings.TrimPrefix(string(text), "gitdir:"))
	if at := strings.Index(dir, "/.git/worktrees/"); at > 0 {
		return dir[:at]
	}
	return ""
}

// git asks the real one. Its stand-in would pass these on, a little later. It runs no program
// that the settings of the checkout name, which can be somebody else's: it may have come out
// of an archive. Nor does it fetch what is missing.
func (c *checkout) git(at, input string, args ...string) (string, error) {
	off, known := c.off[at]
	if !known {
		var err error
		if off, err = filters(at); err != nil {
			return "", err
		}
		if c.off == nil {
			c.off = map[string][]string{}
		}
		c.off[at] = off
	}
	return ask(at, input, off, args...)
}

// filters are the programs Git would run on the content of files by the checkout's own
// settings, wherever Git finds those.
func filters(top string) (off []string, err error) {
	out, err := ask(top, "", nil, "config", "--null", "--show-scope", "--name-only", "--get-regexp", `^filter\.`)
	if none, ok := err.(*exec.ExitError); err != nil && !(ok && none.ExitCode() == 1) {
		return nil, err
	}
	for list := strings.Split(out, "\x00"); len(list) > 1; list = list[2:] {
		if list[0] == "local" || list[0] == "worktree" {
			if strings.Contains(list[1], "=") {
				return nil, errors.New("a filter that cannot be turned off")
			}
			value := "="
			if strings.HasSuffix(list[1], ".required") {
				value = "=false"
			}
			off = append(off, "-c", list[1]+value)
		}
	}
	return off, nil
}

func ask(top, input string, off []string, args ...string) (string, error) {
	ctx, stop := context.WithTimeout(context.Background(), listing)
	defer stop()
	run := gitIn(ctx, top, off, args...)
	run.Stdin = strings.NewReader(input)
	out, err := run.Output()
	return string(out), err
}

func gitIn(ctx context.Context, top string, off []string, args ...string) *exec.Cmd {
	off = append([]string{"-C", os.Native(top), "-c", "core.fsmonitor=false", "-c", "log.showSignature=false"}, off...)
	run := exec.CommandContext(ctx, "git", append(off, args...)...)
	for _, pair := range os.Environ() {
		if name, _, _ := strings.Cut(pair, "="); !strings.HasPrefix(name, "GIT_") {
			run.Env = append(run.Env, pair)
		}
	}
	run.Env = append(run.Env, "GIT_OPTIONAL_LOCKS=0", "GIT_NO_LAZY_FETCH=1", "GIT_ALLOW_PROTOCOL=none", "HOV_GUARD_GIT=off", "LC_ALL=C")
	run.WaitDelay = 100 * time.Millisecond
	return run
}

// copyFile replaces the copy in one step. It gives up on a file that has grown, and when the time
// is over.
func copyFile(from, to string, mode fs.FileMode, size int64, until time.Time) error {
	in, err := os.OpenFile(from, os.O_RDONLY|plainly|atOnce, 0)
	if err != nil {
		return err
	}
	defer in.Close()
	info, err := in.Stat()
	if err != nil || !info.Mode().IsRegular() {
		return errors.New("not a plain file")
	}
	out, err := os.CreateTemp(filepath.Dir(to), ".new-*")
	if err != nil {
		return err
	}
	for left := size + 1; err == nil; left -= largest {
		if left <= 0 || time.Now().After(until) {
			err = errors.New("too large by now, or too slow")
			break
		}
		if _, err = io.CopyN(out, in, min(left, largest)); err == io.EOF {
			err = nil
			break
		}
	}
	err = errors.Join(err, out.Chmod(mode), out.Close(), os.Chtimes(out.Name(), info.ModTime(), info.ModTime()))
	if err == nil {
		err = os.Rename(out.Name(), to)
	}
	if err != nil {
		os.Remove(out.Name())
	}
	return err
}

// room reports whether the disk has space for so many bytes more.
func room(store string, size int64) error {
	free, err := left(store)
	if err != nil {
		return err
	}
	if free-size < spareDisk {
		return syscall.ENOSPC
	}
	return nil
}

// grown adds to the count of bytes copied since the last sweep.
func grown(store string, added int64) {
	path := filepath.Join(store, ".size")
	free := lock(path, waiting)
	if free == nil {
		return
	}
	defer free()
	os.WriteFile(path, []byte(strconv.FormatInt(sizeOf(store)+added, 10)), 0o600)
}

func sizeOf(store string) int64 {
	text, _ := os.ReadFile(filepath.Join(store, ".size"))
	size, _ := strconv.ParseInt(strings.TrimSpace(string(text)), 10, 64)
	return size
}

// due reports whether it is time to sweep, and notes that it is being done: once an hour, or
// once in a while when all copies together could have passed the ceiling.
func due(store string) bool {
	mark := filepath.Join(store, ".swept")
	if info, err := os.Stat(mark); err == nil && time.Since(info.ModTime()) < time.Hour {
		if sizeOf(store) <= ceiling || time.Since(info.ModTime()) < rest {
			return false
		}
	}
	return os.WriteFile(mark, nil, 0o600) == nil && os.Chtimes(mark, time.Now(), time.Now()) == nil
}

// Tidy is the argument that makes this program sweep the copies and do nothing else.
const Tidy = "--tidy"

// tidy sweeps in a process of its own, which no command waits for: with some ten thousand
// copies on a busy disk it takes longer than a command may be held up.
var tidy = func(store string) {
	self, err := os.Executable()
	if err != nil {
		return
	}
	run := exec.Command(os.Native(self), Tidy)
	apart(run)
	if run.Start() == nil {
		run.Process.Release()
	}
}

// Sweep is what that process does.
func Sweep() {
	yield()
	time.AfterFunc(rest, func() { os.Exit(1) })
	if store, err := open(); err == nil {
		sweep(store)
	}
}

// Which copies go first when there are too many.
const (
	remakes = iota // of a checkout where everything is still there: they can be made again
	unsaid         // a loss that nobody was told of
	orphans        // of a checkout where something is gone and nobody has looked since
	recent         // of one that was looked at within the hour
	atWork         // of one where a command is running: these stay
)

// givenUp is what a checkout's copies, or all there is of it, are called while they are being
// removed: no checkout has this name, see folder.
const givenUp = "~given-up"

// sweep removes the copies that are past their time, and some when there are too many.
func sweep(store string) {
	free := lock(filepath.Join(store, ".sweeping"), 0)
	if free == nil {
		return
	}
	defer free()
	before := sizeOf(store)
	type old struct {
		dir  string
		turn int
		at   time.Time
		size int64
	}
	var all, told []old
	var total, owed int64
	weigh := func(dir string) (size int64) {
		filepath.WalkDir(dir, func(_ string, d fs.DirEntry, err error) error {
			if err == nil && d.Type().IsRegular() {
				if info, err := d.Info(); err == nil {
					size += info.Size()
				}
			}
			return nil
		})
		return size
	}
	checkouts, _ := os.ReadDir(store)
	for _, entry := range checkouts {
		dir := filepath.Join(store, entry.Name())
		if !entry.IsDir() {
			if info, err := entry.Info(); err == nil && ((strings.HasPrefix(entry.Name(), ".first-") || strings.HasPrefix(entry.Name(), ".left-") || strings.HasPrefix(entry.Name(), ".work-") || strings.HasPrefix(entry.Name(), ".all-")) && time.Since(info.ModTime()) > stays ||
				strings.HasPrefix(entry.Name(), ".from-") && time.Since(info.ModTime()) > 24*time.Hour) {
				os.Remove(dir)
			}
			continue
		}
		if strings.HasPrefix(entry.Name(), givenUp) { // by a sweep that was cut off
			os.RemoveAll(dir)
			continue
		}
		os.RemoveAll(filepath.Join(dir, givenUp))
		// A hook was stopped while it copied, unless one is copying now. How old they are says nothing:
		// a copy has the time of its file.
		if halves, _ := filepath.Glob(filepath.Join(dir, ".new-*")); len(halves) > 0 {
			if free := lock(filepath.Join(dir, "lock"), 0); free != nil {
				for _, half := range halves {
					os.Remove(half)
				}
				free()
			}
		}
		taken, _ := os.ReadDir(filepath.Join(dir, "taken"))
		for _, one := range taken {
			info, err := one.Info()
			if err != nil {
				continue
			}
			path := filepath.Join(dir, "taken", one.Name())
			if time.Since(info.ModTime()) > stays {
				os.RemoveAll(path)
				continue
			}
			size := weigh(path)
			if strings.HasSuffix(path, "-quiet") {
				total += size
				all = append(all, old{path, unsaid, info.ModTime(), size})
			} else {
				owed += size
				told = append(told, old{path, 0, info.ModTime(), size})
			}
		}
		os.Remove(filepath.Join(dir, "taken")) // when it is empty
		info, err := os.Stat(filepath.Join(dir, "state.json"))
		if err != nil { // a command that was cut off
			if info, err = entry.Info(); err != nil {
				continue
			}
		}
		if time.Since(info.ModTime()) > stays {
			if _, err := os.Stat(filepath.Join(dir, "taken")); err != nil {
				giveUp(dir, info.ModTime(), dir, filepath.Join(store, givenUp+"-"+entry.Name()))
			}
			continue
		}
		if size := weigh(filepath.Join(dir, "files")) + weigh(lastPack(dir)); size > 0 {
			total += size
			all = append(all, old{dir, remakes, info.ModTime(), size})
		}
	}
	// An agent was told that these stay for two weeks. A few of them take most of the space.
	sort.Slice(told, func(i, j int) bool { return told[i].size > told[j].size })
	for _, one := range told {
		if owed <= promised {
			break
		}
		os.RemoveAll(one.dir)
		owed -= one.size
	}
	if total > ceiling {
		for i, one := range all {
			if one.turn == remakes {
				all[i].turn = turnOf(one.dir, one.at)
			}
		}
		sort.Slice(all, func(i, j int) bool {
			a, b := all[i], all[j]
			return a.turn < b.turn || a.turn == b.turn && a.at.Before(b.at)
		})
		for _, one := range all {
			if total <= ceiling*3/4 || one.turn == atWork {
				break
			}
			if one.turn == unsaid {
				os.RemoveAll(one.dir)
			} else if !giveUp(one.dir, one.at, filepath.Join(one.dir, "files"), filepath.Join(one.dir, givenUp)) {
				continue
			} else if last := lastPack(one.dir); last != "" {
				os.RemoveAll(last)
			}
			total -= one.size
		}
	}
	grown(store, total-before) // what was copied meanwhile counts
}

// turnOf tells how much the copies of a checkout, last looked at then, are needed.
func turnOf(dir string, at time.Time) int {
	var c checkout
	if text, err := os.ReadFile(filepath.Join(dir, "state.json")); err != nil || json.Unmarshal(text, &c) != nil {
		return orphans
	}
	if len(c.Busy) > 0 && time.Since(time.Unix(0, c.Busy[len(c.Busy)-1].From)) < busy {
		return atWork
	}
	if time.Since(at) < time.Hour {
		return recent
	}
	for path := range renamed(c.Files, unescaped) {
		if _, err := os.Lstat(filepath.Join(c.Top, path)); err != nil {
			return orphans
		}
	}
	return remakes
}

// giveUp removes the copies of a checkout, or all there is of it, unless a command has come
// since. The next one waits no longer than it takes to move them out of the way.
func giveUp(dir string, at time.Time, what, gone string) bool {
	free := lock(filepath.Join(dir, "lock"), 0)
	if free == nil {
		return false
	}
	state := filepath.Join(dir, "state.json")
	if info, err := os.Stat(state); err == nil && !info.ModTime().Equal(at) {
		free()
		return false
	}
	err := os.Rename(what, gone)
	if err == nil && what != dir { // else a new command can have one there by now
		os.Remove(state)
	}
	free()
	os.RemoveAll(gone)
	return err == nil
}

func sample(names []string) string {
	if len(names) <= 5 {
		return strings.Join(names, ", ")
	}
	return fmt.Sprintf("%s and %d more", strings.Join(names[:5], ", "), len(names)-5)
}

func quoted(word string) string { return "'" + strings.ReplaceAll(word, "'", `'\''`) + "'" }
