package main

import (
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"syscall"

	"golang.org/x/sys/unix"
)

type batch struct {
	dir     string
	receipt string
}

func create(path string, data []byte) error {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	_, err = f.Write(data)
	return errors.Join(err, f.Close())
}

// Each fixed producer has bounded output. Match the shell's waves of four;
// wait for every member of a wave, even when one of them fails.
func prepare(count int, produce func(int) ([]byte, error)) (batch, error) {
	dir, err := os.MkdirTemp(".", ".stage-")
	if err != nil {
		return batch{}, err
	}
	names := make([]string, count+2)
	names[0], names[count+1] = ".", "SHA256SUMS"
	digests := make([]string, count)
	failures := make([]error, count)
	for start := 0; start < count; start += 4 {
		var wave sync.WaitGroup
		for i := start; i < min(start+4, count); i++ {
			wave.Go(func() {
				data, err := produce(i)
				if err != nil {
					failures[i] = fmt.Errorf("job %d: %w", i, err)
					return
				}
				name := fmt.Sprintf("job-%02d", i)
				names[i+1] = name
				digests[i] = fmt.Sprintf("%x  %s\n", sha256.Sum256(data), name)
				failures[i] = create(filepath.Join(dir, name), data)
			})
		}
		wave.Wait()
		if err := errors.Join(failures...); err != nil {
			return batch{}, err
		}
	}
	manifest := []byte(strings.Join(digests, ""))
	if err := create(filepath.Join(dir, "SHA256SUMS"), manifest); err != nil {
		return batch{}, err
	}

	// Capture identities before publication, never from a competing winner.
	return inventory(dir, names, manifest)
}

func inventory(dir string, names []string, manifest []byte) (batch, error) {
	var receipt strings.Builder
	fmt.Fprintf(&receipt, "%x  SHA256SUMS\n", sha256.Sum256(manifest))
	for _, name := range names {
		info, err := os.Lstat(filepath.Join(dir, name))
		if err != nil {
			return batch{}, err
		}
		stat := info.Sys().(*syscall.Stat_t)
		fmt.Fprintf(&receipt, "%d:%d\n", stat.Dev, stat.Ino)
	}
	return batch{dir, receipt.String()}, nil
}

func moveNew(from, to string) error {
	// Never fall back to a check followed by an overwriting rename.
	return unix.Renameat2(unix.AT_FDCWD, from, unix.AT_FDCWD, to, unix.RENAME_NOREPLACE)
}

func (b batch) publish() error {
	return moveNew(b.dir, "result")
}

func (b batch) commit(out io.Writer) error {
	if err := b.publish(); err != nil {
		return err
	}
	// Receipt delivery can fail AFTER publication. Never roll the result back.
	_, err := io.WriteString(out, b.receipt)
	return err
}
