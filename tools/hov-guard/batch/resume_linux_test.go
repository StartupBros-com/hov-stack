package main

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"strings"
	"testing"

	"golang.org/x/sys/unix"
)

func restartOK(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func TestRestartEveryPrefix(t *testing.T) {
	const count = 20
	for cut := 0; cut <= count; cut++ {
		t.Run(fmt.Sprint(cut), func(t *testing.T) {
			t.Chdir(t.TempDir())
			op := operation{claim: ".claim-test", spec: "fixed\n"}
			calls := make([]int, count)
			produce := func(i int) ([]byte, error) {
				calls[i]++
				return bytes.Repeat([]byte{byte(i)}, jobSize), nil
			}
			// Failed producers can emit a full-sized output. It is not a checkpoint.
			err := op.restart(true, count, func(i int) ([]byte, error) {
				if i == cut {
					return bytes.Repeat([]byte{'x'}, jobSize), io.ErrUnexpectedEOF
				}
				return produce(i)
			})
			if cut < count {
				if !errors.Is(err, io.ErrUnexpectedEOF) {
					t.Fatalf("expected producer failure, got %v", err)
				}
				absent(t)
			} else {
				restartOK(t, err)
			}
			restartOK(t, op.restart(false, count, produce))
			restartOK(t, op.restart(false, count, produce))
			for i, n := range calls {
				data, err := os.ReadFile(fmt.Sprintf("result/job-%02d", i))
				restartOK(t, err)
				if n != 1 || !bytes.Equal(data, bytes.Repeat([]byte{byte(i)}, jobSize)) {
					t.Fatalf("job %d: %d successful calls, unexpected output or count", i, n)
				}
			}
		})
	}
}

func TestCheckpointEvidence(t *testing.T) {
	for _, kind := range []string{"short", "changed", "other slot", "other request", "link", "symlink", "oversize"} {
		t.Run(kind, func(t *testing.T) {
			t.Chdir(t.TempDir())
			op := operation{claim: "claim", spec: "request\n"}
			var calls []int
			produce := func(i int) ([]byte, error) {
				calls = append(calls, i)
				return bytes.Repeat([]byte{byte(i)}, jobSize), nil
			}
			err := op.restart(true, 3, func(i int) ([]byte, error) {
				if i == 2 {
					return nil, io.ErrUnexpectedEOF
				}
				return produce(i)
			})
			if !errors.Is(err, io.ErrUnexpectedEOF) {
				t.Fatal(err)
			}
			const path = "claim/job-01"
			restartOK(t, moveNew(path, "kept"))
			data, err := os.ReadFile("kept")
			restartOK(t, err)
			switch kind {
			case "short":
				restartOK(t, create(path, data[:jobSize]))
			case "changed":
				data[0] ^= 1
				restartOK(t, create(path, data))
			case "other slot":
				other, err := os.ReadFile("claim/job-00")
				restartOK(t, err)
				restartOK(t, create(path, other))
			case "other request":
				other := operation{claim: op.claim, spec: "another\n"}
				_, err := other.checkpoint(1, produce)
				restartOK(t, err)
			case "link":
				restartOK(t, os.Link("kept", path))
			case "symlink":
				restartOK(t, os.Symlink("../kept", path))
			case "oversize":
				restartOK(t, create(path, append(data, 0)))
			}
			calls = nil
			err = op.restart(false, 3, produce)
			if kind == "link" || kind == "symlink" || kind == "oversize" {
				if err == nil || len(calls) != 0 {
					t.Fatalf("unsafe record: calls %v err %v", calls, err)
				}
				absent(t)
				return
			}
			restartOK(t, err)
			if !slices.Equal(calls, []int{1, 2}) {
				t.Fatalf("expected repair then missing job, got %v", calls)
			}
		})
	}
}

func TestResumeCannotRebuildConsumedPublication(t *testing.T) {
	t.Chdir(t.TempDir())
	op := operation{claim: "claim", spec: "fixed\n"}
	restartOK(t, op.restart(true, 1, func(int) ([]byte, error) { return make([]byte, jobSize), nil }))
	restartOK(t, moveNew("result", "kept"))
	unexpected := func(int) ([]byte, error) {
		t.Fatal("repeated producer")
		return nil, nil
	}
	for _, path := range []string{"", "claim/sealed", "claim/committing"} {
		if path != "" {
			restartOK(t, moveNew(path, strings.TrimPrefix(path, "claim/")))
		}
		if op.restart(false, 1, unexpected) == nil {
			t.Fatal("reported missing result as applied")
		}
		absent(t)
	}
}

func TestResumeRequiresMatchingUnlockedClaim(t *testing.T) {
	t.Chdir(t.TempDir())
	op := operation{claim: "claim", spec: "original\n"}
	stop := func(int) ([]byte, error) { return nil, io.ErrUnexpectedEOF }
	if !errors.Is(op.restart(true, 1, stop), io.ErrUnexpectedEOF) {
		t.Fatal("start did not reach producer")
	}
	unexpected := func(int) ([]byte, error) {
		t.Fatal("conflicting producer")
		return nil, nil
	}
	other := operation{claim: op.claim, spec: "modified\n"}
	if op.restart(true, 1, unexpected) == nil || other.restart(false, 1, unexpected) == nil {
		t.Fatal("accepted duplicate start or changed request")
	}
	lock, err := os.Open(op.claim)
	restartOK(t, err)
	defer lock.Close()
	restartOK(t, unix.Flock(int(lock.Fd()), unix.LOCK_EX|unix.LOCK_NB))
	if err := op.restart(false, 1, unexpected); !errors.Is(err, unix.EWOULDBLOCK) {
		t.Fatalf("expected contention, got %v", err)
	}
	absent(t)
}

func TestResumeInputBoundsAndLegacyClaim(t *testing.T) {
	t.Chdir(t.TempDir())
	id := strings.Repeat("b", 32)
	for _, args := range []string{"resume", "start .. dec 1", "start " + id + " other 1", "start " + id + " dec 19", "start " + id + " hex 1 2", "start " + id + " dec 1 01", "start " + id + " dec " + strings.Repeat("1", 21)} {
		if run(strings.Fields(args)) == nil {
			t.Fatalf("accepted %q", args)
		}
	}
	if entries, err := os.ReadDir("."); err != nil || len(entries) != 0 {
		t.Fatalf("unexpected effects: %v %v", entries, err)
	}
	restartOK(t, os.Mkdir(".claim-"+id, 0700))
	for _, verb := range []string{"start", "resume"} {
		if run([]string{verb, id, "dec", "1"}) == nil {
			t.Fatal("accepted a non-resumable claim")
		}
	}
	absent(t)
}
