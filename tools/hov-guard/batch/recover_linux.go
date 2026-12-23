package main

import (
	"crypto/sha256"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"

	"golang.org/x/sys/unix"
)

// The caller retains an ID across process restarts, independently of stdout.
type operation struct {
	claim, spec, pause string
	observe            bool
	guard              *authority
}

func validID(id string) bool {
	return len(id) == 32 && strings.Trim(id, "0123456789abcdef") == ""
}

func parseOperation(args []string) (*operation, error) {
	if len(args) > 0 && args[0] == "guarded" {
		if len(args) != 8 || !filepath.IsAbs(args[5]) || !filepath.IsAbs(args[6]) || !filepath.IsAbs(args[7]) {
			return nil, fmt.Errorf("expected guarded ID COUNT MODE WRITER /guard /grants /witness")
		}
	} else if len(args) != 5 && !(len(args) == 6 && args[0] == "attempt") {
		return nil, fmt.Errorf("expected attempt|observe|prepared ID COUNT MODE WRITER [pause]")
	}
	id := args[1]
	if !validID(id) {
		return nil, fmt.Errorf("expected 32 lowercase hex digits")
	}
	op := &operation{claim: ".claim-" + id, observe: args[0] == "observe"}
	op.spec = "batch-v1 " + strings.Join(args[1:5], " ") + "\n"
	if args[0] == "guarded" {
		op.guard = &authority{id: id, binary: args[5], db: args[6], witness: args[7]}
	}
	if len(args) == 6 {
		switch args[5] {
		case "claimed", "staged", "sealed", "published":
			op.pause = args[5]
		default:
			return nil, fmt.Errorf("unknown interruption point")
		}
	}
	return op, nil
}

func (op operation) at(step string) error {
	if op.pause == step {
		return barrier()
	}
	return nil
}

func (op operation) attempt(count int, produce func(int) ([]byte, error), out io.Writer) error {
	// A claim survives even a failed or interrupted producer. A duplicate ID
	// must never be a request to rerun it, including with changed arguments.
	if err := os.Mkdir(op.claim, 0700); err != nil {
		return err
	}
	if err := op.at("claimed"); err != nil {
		return err
	}
	b, err := prepare(count, produce)
	if err != nil {
		return err
	}
	if err := op.at("staged"); err != nil {
		return err
	}
	if err := op.seal(b); err != nil {
		return err
	}
	if err := op.at("sealed"); err != nil {
		return err
	}
	if op.guard != nil {
		if err := op.guard.dispatch(); err != nil {
			return err
		}
	}
	if err := b.publish(); err != nil {
		return err
	}
	if err := op.at("published"); err != nil {
		return err
	}
	_, err = io.WriteString(out, b.receipt)
	return err
}

// The fixture owns a trusted, quiescent parent. Reject non-regular entries,
// symlinks, extra links and oversized files before reading any data.
func regular(path string, limit int, links uint64) ([]byte, os.FileInfo, error) {
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Size() > int64(limit) || uint64(info.Sys().(*syscall.Stat_t).Nlink) != links {
		return nil, nil, fmt.Errorf("unexpected file: %s", path)
	}
	f, err := os.OpenFile(path, os.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK, 0)
	if err != nil {
		return nil, nil, err
	}
	defer f.Close()
	opened, err := f.Stat()
	if err != nil || !os.SameFile(info, opened) {
		return nil, nil, fmt.Errorf("file changed: %s", path)
	}
	data, err := io.ReadAll(io.LimitReader(f, int64(limit)+1))
	if err != nil || int64(len(data)) != info.Size() {
		return nil, nil, fmt.Errorf("incomplete read: %s", path)
	}
	return data, info, nil
}

func (op operation) seal(b batch) error {
	proof := filepath.Join(op.claim, "proof")
	if err := create(proof, []byte(op.spec+b.receipt)); err != nil {
		return err
	}
	// Pin the same proof inode on both sides of publication. A copied marker
	// (even a copy of the entire result tree) is not this operation's result.
	return os.Link(proof, filepath.Join(b.dir, "ORIGIN"))
}

// The trusted fixture pauses its publisher after seal, before rename. Never
// accept the published result or a copied receipt as a prepared candidate.
func (op operation) prepared(count, size int) bool {
	if _, err := os.Lstat("result"); !os.IsNotExist(err) {
		return false
	}
	entries, err := os.ReadDir(".")
	if err != nil {
		return false
	}
	for _, e := range entries {
		if e.IsDir() && strings.HasPrefix(e.Name(), ".stage-") && op.matchesAt(e.Name(), count, size) {
			return true
		}
	}
	return false
}

func (op operation) matches(count, size int) bool {
	return op.matchesAt("result", count, size)
}

func (op operation) matchesAt(path string, count, size int) bool {
	for _, dir := range []string{op.claim, path} {
		if info, err := os.Lstat(dir); err != nil || !info.IsDir() {
			return false
		}
	}
	proof, pinned, err := regular(filepath.Join(op.claim, "proof"), 2048, 2)
	if err != nil {
		return false
	}
	origin, err := os.Lstat(filepath.Join(path, "ORIGIN"))
	if err != nil || !os.SameFile(pinned, origin) {
		return false
	}
	dir, err := os.Open(path)
	if err != nil {
		return false
	}
	defer dir.Close()
	entries, err := dir.Readdirnames(count + 3)
	if err != nil || len(entries) != count+2 {
		return false
	}
	names := []string{"."}
	var sums strings.Builder
	for i := range count {
		name := fmt.Sprintf("job-%02d", i)
		data, _, err := regular(filepath.Join(path, name), size, 1)
		if err != nil || len(data) != size {
			return false
		}
		fmt.Fprintf(&sums, "%x  %s\n", sha256.Sum256(data), name)
		names = append(names, name)
	}
	manifest, _, err := regular(filepath.Join(path, "SHA256SUMS"), sums.Len(), 1)
	if err != nil || string(manifest) != sums.String() {
		return false
	}
	actual, err := inventory(path, append(names, "SHA256SUMS"), manifest)
	return err == nil && string(proof) == op.spec+actual.receipt
}
