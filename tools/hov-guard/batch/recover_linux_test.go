package main

import (
	"errors"
	"io"
	"os"
	"strings"
	"sync/atomic"
	"testing"
)

func TestClaimPrecedesProducer(t *testing.T) {
	for _, fail := range []bool{false, true} {
		t.Chdir(t.TempDir())
		op := operation{claim: ".claim-test", spec: "example\n"}
		calls := 0
		producer := func(i int) ([]byte, error) {
			calls++ // One job per attempt.
			if fail {
				return nil, io.ErrUnexpectedEOF
			}
			return fixture(i)
		}
		err := op.attempt(1, producer, io.Discard)
		if fail && !errors.Is(err, io.ErrUnexpectedEOF) || !fail && err != nil {
			t.Fatal(err)
		}
		if op.matches(1, 3) == fail {
			t.Fatalf("wrong observation after fail=%v", fail)
		}
		for _, spec := range []string{op.spec, "other\n"} {
			op.spec = spec
			if err := op.attempt(1, producer, io.Discard); !errors.Is(err, os.ErrExist) || calls != 1 {
				t.Fatalf("retry: calls=%d err=%v", calls, err)
			}
		}
		if op.matches(1, 3) {
			t.Fatal("accepted changed intent")
		}
	}
}

func TestObservationRequiresExactEvidence(t *testing.T) {
	for _, kind := range []string{"extra", "symlink", "copied", "changed", "proof", "missing", "short", "manifest", "alias"} {
		t.Run(kind, func(t *testing.T) {
			t.Chdir(t.TempDir())
			op := operation{claim: ".claim-test", spec: "example\n"}
			must := func(err error) {
				t.Helper()
				if err != nil {
					t.Fatal(err)
				}
			}
			must(op.attempt(2, fixture, io.Discard))
			if !op.matches(2, 3) {
				t.Fatal("missed intact batch")
			}
			const job = "result/job-00"
			switch kind {
			case "extra":
				must(create("result/extra", nil))
			case "alias":
				must(os.Link(job, "alias"))
			case "proof":
				must(os.Rename("result/ORIGIN", "kept"))
				proof, err := os.ReadFile("kept")
				must(err)
				must(create("result/ORIGIN", proof))
			case "manifest":
				must(os.Rename("result/SHA256SUMS", "kept"))
				must(create("result/SHA256SUMS", []byte("bad")))
			default:
				must(os.Rename(job, "kept"))
				switch kind {
				case "symlink":
					must(os.Symlink("../kept", job))
				case "copied":
					data, err := fixture(0)
					must(err)
					must(create(job, data))
				case "changed":
					must(create(job, []byte("bad")))
				case "short":
					must(create(job, nil))
				}
			}
			if op.matches(2, 3) {
				t.Fatal("accepted altered evidence")
			}
		})
	}
}

func TestConcurrentClaim(t *testing.T) {
	t.Chdir(t.TempDir())
	op := operation{claim: ".claim-test", spec: "example\n"}
	var calls atomic.Int32
	start := make(chan struct{})
	results := make(chan error, 8)
	for range 8 {
		go func() {
			<-start
			results <- op.attempt(5, func(i int) ([]byte, error) {
				calls.Add(1)
				return fixture(i)
			}, io.Discard)
		}()
	}
	close(start)
	winners := 0
	for range 8 {
		if err := <-results; err == nil {
			winners++
		} else if !errors.Is(err, os.ErrExist) {
			t.Error(err)
		}
	}
	if winners != 1 || calls.Load() != 5 || !op.matches(5, 3) {
		t.Fatalf("winners=%d producer calls=%d", winners, calls.Load())
	}
}

func TestInvalidRecoveryArguments(t *testing.T) {
	t.Chdir(t.TempDir())
	id := strings.Repeat("a", 32)
	for _, command := range []string{
		"observe", "attempt .. 1 ok 1", "attempt " + id + " 01 ok 1",
		"attempt " + id + " 1 ok 1 unexpected", "observe " + id + " 1 ok 1 claimed",
	} {
		if err := run(strings.Fields(command)); err == nil {
			t.Fatalf("accepted %s", command)
		}
	}
	if names, err := os.ReadDir("."); err != nil || len(names) != 0 {
		t.Fatalf("unexpected effects: %v %v", names, err)
	}
}
