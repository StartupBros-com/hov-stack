package spare

import (
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"time"
)

// A script that is started in another folder can delete a checkout, and the command has not a word
// of that. So each session has a list of the checkouts it worked in, and the hook after a command
// looks whether they are all there.
type work struct {
	Tops map[string]workplace `json:"tops,omitempty"`
	Runs []run                `json:"runs,omitempty"` // the commands that have not come back
	Also []passed             `json:"also,omitempty"`
}

// passed is what one agent of the session was told, for another that had a command running too:
// nobody can say which of the two did it.
type passed struct {
	message
	Top string `json:"top"`
}

type workplace struct {
	Disk uint64 `json:"disk"`
	Owed bool   `json:"owed,omitempty"` // gone, and a command that can have done it has not been told
}

func workOf(store, session string) string {
	return filepath.Join(store, fmt.Sprintf(".work-%x", sha256.Sum256([]byte(sessionOf(session))))[:30])
}

func workIn(store, session string) (w work) {
	if text, err := os.ReadFile(workOf(store, session)); err != nil || json.Unmarshal(text, &w) != nil {
		w = work{}
	}
	if w.Tops == nil {
		w.Tops = map[string]workplace{}
	}
	return w
}

// change writes the list anew, one hook at a time.
func change(store, session string, how func(w *work)) {
	free := lock(workOf(store, session)+".lock", answers)
	if free == nil {
		return
	}
	defer free()
	w := workIn(store, session)
	how(&w)
	text, err := json.Marshal(w)
	next := workOf(store, session) + ".next"
	if err != nil || os.WriteFile(next, text, 0o600) != nil || os.Rename(next, workOf(store, session)) != nil {
		os.Remove(next)
	}
}

// worked puts checkouts on the list, each with the disk it is on.
func worked(store, session string, tops []string) {
	has := workIn(store, session).Tops
	added := map[string]workplace{}
	for _, top := range tops {
		if was, ok := has[top]; ok && !was.Owed {
			continue
		}
		if there(top) == nil {
			added[top] = workplace{Disk: diskOf(top)}
		}
	}
	if len(added) > 0 {
		change(store, session, func(w *work) {
			for top, is := range added {
				w.Tops[top] = is
			}
		})
	}
}

// begins notes that a command starts. What is gone by now went between two commands, as when a
// person or another chat closes a worktree: nobody is told, unless one that is still running can
// have done it.
func begins(store string, ev Event) {
	gone, _ := missing(store, ev.Session)
	change(store, ev.Session, func(w *work) {
		now := time.Now()
		w.Runs = slices.DeleteFunc(w.Runs, func(one run) bool { return now.UnixNano()-one.From > int64(busy) })
		for _, top := range gone {
			if is, ok := w.Tops[top]; ok && (is.Owed || len(w.Runs) > 0) {
				is.Owed = true
				w.Tops[top] = is
			} else {
				delete(w.Tops, top)
			}
		}
		for top, is := range w.Tops {
			if is.Owed && !slices.Contains(gone, top) { // it is back
				is.Owed = false
				w.Tops[top] = is
			}
		}
		w.Runs = append(w.Runs, run{By: ev.Session, Command: markOf(ev.Command), From: now.UnixNano()})
	})
}

// comesBack notes that a command is back, that these of the checkouts have been looked at, what its
// agent has heard from others, and what it was told that others have to hear as well.
func comesBack(store string, ev Event, done []string, heard, told []passed) {
	change(store, ev.Session, func(w *work) {
		w.Also = slices.DeleteFunc(w.Also, func(one passed) bool {
			return slices.Contains(heard, one) || time.Since(time.Unix(one.At, 0)) > stays
		})
		if i := slices.IndexFunc(w.Runs, func(one run) bool { return one.By == ev.Session && one.Command == markOf(ev.Command) }); i >= 0 && !ev.Goes {
			w.Runs = slices.Delete(w.Runs, i, i+1)
		}
		others := map[string]bool{ev.Session: true}
		for _, one := range w.Runs {
			if others[one.By] {
				continue
			}
			others[one.By] = true
			for _, message := range told {
				message.To, message.At = one.By, time.Now().Unix()
				w.Also = append(w.Also, message)
			}
		}
		for _, top := range ev.gone {
			if slices.Contains(done, top) {
				delete(w.Tops, top)
			} else if is, ok := w.Tops[top]; ok { // others were at work there, or time was up
				is.Owed = true
				w.Tops[top] = is
			}
		}
	})
}

func markOf(command string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(command)))[:16] }

var there = func(top string) error {
	_, err := os.Lstat(filepath.Join(top, ".git"))
	return err
}

// missing gives those on the list that are not there any more, and which of them were gone when
// the last command began. One on a disk that was taken off is not gone, and one on a network that
// does not answer is not waited for.
func missing(store, session string) (gone, owed []string) {
	list := workIn(store, session).Tops
	found := make(chan string, len(list)) // "" for one that is there
	for top, was := range list {
		go func() {
			if err := there(top); errors.Is(err, fs.ErrNotExist) && diskOf(top) == was.Disk {
				found <- top
			} else {
				found <- ""
			}
		}()
	}
	late := time.After(answers)
	for range list {
		select {
		case top := <-found:
			if top != "" {
				gone = append(gone, top)
				if list[top].Owed {
					owed = append(owed, top)
				}
			}
			continue
		case <-late:
		}
		break
	}
	slices.Sort(gone)
	return gone, owed
}

// diskOf tells the disk that a path is on, or was when it is gone.
func diskOf(path string) uint64 {
	for {
		if info, err := os.Lstat(path); err == nil {
			return disk(info)
		}
		up := filepath.Dir(path)
		if up == path {
			return 0
		}
		path = up
	}
}
