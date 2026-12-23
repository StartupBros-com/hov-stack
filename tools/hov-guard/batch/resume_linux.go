package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"golang.org/x/sys/unix"
)

// Only these deterministic, stdout-only jobs are eligible for re-execution.
// The older attempt/observe protocol never authorizes a resume.
const jobSize = 4096

func runRestart(args []string) error {
	if len(args) != 4 && len(args) != 5 {
		return fmt.Errorf("expected start|resume ID dec|hex INPUTS [pause]")
	}
	id, mode, inputs := args[1], args[2], args[3]
	if !validID(id) || len(inputs) < 1 || len(inputs) > 20 || strings.Trim(inputs, "12345678") != "" {
		return fmt.Errorf("expected 32 lowercase hex ID and 1..20 input digits in 1..8")
	}
	format := map[string]string{"dec": `%04095d\0`, "hex": `%04095x\0`}[mode]
	if format == "" {
		return fmt.Errorf("unknown producer")
	}
	op := operation{claim: ".claim-" + id}
	if len(args) == 5 {
		op.pause = args[4]
		if op.pause != "sealed" && op.pause != "published" {
			n, err := strconv.Atoi(op.pause)
			if err != nil || n < 0 || n > len(inputs) || strconv.Itoa(n) != op.pause {
				return fmt.Errorf("invalid pause")
			}
		}
	}
	binary, err := os.ReadFile(printfPath)
	if err != nil {
		return err
	}
	op.spec = fmt.Sprintf("restart-v1 %s %x LC_ALL=C %s %s\n", id, sha256.Sum256(binary), format, inputs)
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	produce := func(i int) ([]byte, error) {
		return printJob(ctx, format, strconv.Itoa(int(inputs[i]-'0')*100+i))
	}
	if err := op.restart(args[0] == "start", len(inputs), produce); err != nil {
		return err
	}
	_, err = fmt.Println("applied")
	return err
}

func (op operation) restart(start bool, count int, produce func(int) ([]byte, error)) error {
	// Lock before exposing the complete request. A dead process cannot leave
	// a stale lock, and a second start cannot replace even an old v1 claim.
	dir := op.claim
	if start {
		var err error
		dir, err = os.MkdirTemp(".", ".start-")
		if err != nil {
			return err
		}
		if err := create(filepath.Join(dir, "request"), []byte(op.spec)); err != nil {
			return err
		}
	}
	lock, err := os.OpenFile(dir, os.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW, 0)
	if err != nil {
		return err
	}
	defer lock.Close()
	if err := unix.Flock(int(lock.Fd()), unix.LOCK_EX|unix.LOCK_NB); err != nil {
		return err
	}
	if start {
		if err := moveNew(dir, op.claim); err != nil {
			return err
		}
	}
	request := filepath.Join(op.claim, "request")
	committing := filepath.Join(op.claim, "committing")
	_, err = os.Lstat(committing)
	building := errors.Is(err, os.ErrNotExist)
	intent := committing
	if building {
		intent = request
	}
	record, _, err := regular(intent, len(op.spec), 1)
	if err != nil || string(record) != op.spec {
		return fmt.Errorf("missing or conflicting request")
	}

	sealed := operation{claim: filepath.Join(op.claim, "sealed"), spec: op.spec}
	if _, err := os.Lstat("result"); !errors.Is(err, os.ErrNotExist) {
		if err == nil && sealed.matches(count, jobSize) {
			return nil
		}
		return fmt.Errorf("destination unavailable or not our publication")
	}
	if building {
		if _, err := os.Lstat(sealed.claim); errors.Is(err, os.ErrNotExist) {
			if err := op.stageJobs(sealed.claim, count, produce); err != nil {
				return err
			}
		} else if err != nil {
			return err
		}
		// Consume the right to build before publication. Even losing both
		// the proof directory and the result cannot recreate this request.
		if err := moveNew(request, committing); err != nil {
			return err
		}
	}
	if err := op.at("sealed"); err != nil {
		return err
	}
	source := filepath.Join(sealed.claim, "data")
	if !sealed.matchesAt(source, count, jobSize) {
		return fmt.Errorf("sealed batch unavailable or inconsistent")
	}
	if err := moveNew(source, "result"); err != nil {
		return err
	}
	return op.at("published")
}

func (op operation) stageJobs(destination string, count int, produce func(int) ([]byte, error)) error {
	// Serial producers make every prefix an exact interruption point. Keep at
	// most 20 x 4 KiB, then use the ordinary batch inventory and proof format.
	jobs := make([][]byte, count)
	for i := range count {
		if err := op.at(strconv.Itoa(i)); err != nil {
			return err
		}
		data, err := op.checkpoint(i, produce)
		if err != nil {
			return fmt.Errorf("job %d: %w", i, err)
		}
		jobs[i] = data
	}
	if err := op.at(strconv.Itoa(count)); err != nil {
		return err
	}
	b, err := prepare(count, func(i int) ([]byte, error) { return jobs[i], nil })
	if err != nil {
		return err
	}
	container, err := os.MkdirTemp(op.claim, ".seal-")
	if err != nil {
		return err
	}
	candidate := operation{claim: container, spec: op.spec}
	if err := candidate.seal(b); err != nil {
		return err
	}
	if err := moveNew(b.dir, filepath.Join(container, "data")); err != nil {
		return err
	}
	return moveNew(container, destination)
}

func (op operation) checkpoint(i int, produce func(int) ([]byte, error)) ([]byte, error) {
	name := fmt.Sprintf("job-%02d", i)
	path := filepath.Join(op.claim, name)
	digest := func(data []byte) []byte {
		h := sha256.New()
		h.Write([]byte(op.spec + name))
		h.Write(data)
		return h.Sum(nil)
	}
	const recordSize = jobSize + sha256.Size
	if _, err := os.Lstat(path); err == nil {
		record, _, err := regular(path, recordSize, 1)
		if err != nil {
			return nil, err
		}
		if len(record) == recordSize && bytes.Equal(record[jobSize:], digest(record[:jobSize])) {
			return record[:jobSize], nil
		}
		// A kill during create can leave a short record. Preserve it without
		// overwriting anything; the next attempt can still fill the hole.
		bad, err := os.MkdirTemp(op.claim, ".invalid-")
		if err != nil {
			return nil, err
		}
		if err := moveNew(path, filepath.Join(bad, name)); err != nil {
			return nil, err
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	data, err := produce(i)
	if err != nil {
		return nil, err
	}
	if len(data) != jobSize {
		return nil, fmt.Errorf("incomplete output")
	}
	if err := create(path, append(data, digest(data)...)); err != nil {
		return nil, err
	}
	return data, nil
}
