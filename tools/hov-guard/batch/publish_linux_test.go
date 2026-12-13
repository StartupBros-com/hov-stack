package main

import (
	"bytes"
	"errors"
	"io"
	"os"
	"strings"
	"testing"
)

func fixture(i int) ([]byte, error) { return []byte{byte(i), 0, 255}, nil }

func absent(t *testing.T) {
	t.Helper()
	if _, err := os.Lstat("result"); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("expected no publication, got %v", err)
	}
}

func TestCompleteBatch(t *testing.T) {
	t.Chdir(t.TempDir())
	b, err := prepare(5, fixture)
	if err != nil {
		t.Fatal(err)
	}
	absent(t)
	var receipt bytes.Buffer
	if err := b.commit(&receipt); err != nil {
		t.Fatal(err)
	}
	if lines := strings.Count(receipt.String(), "\n"); lines != 8 {
		t.Fatalf("expected manifest digest and seven identities, got %q", receipt.String())
	}
	entries, err := os.ReadDir("result")
	if err != nil || len(entries) != 6 || entries[0].Name() != "SHA256SUMS" {
		t.Fatalf("incomplete result: %v %v", entries, err)
	}
	for i, entry := range entries[1:] {
		data, err := os.ReadFile("result/" + entry.Name())
		if err != nil || !bytes.Equal(data, []byte{byte(i), 0, 255}) {
			t.Fatalf("job %d: got %q, %v", i, data, err)
		}
	}
}

func TestFailedProducer(t *testing.T) {
	t.Chdir(t.TempDir())
	_, err := prepare(5, func(i int) ([]byte, error) {
		if i == 4 {
			return []byte("partial"), io.ErrUnexpectedEOF
		}
		return fixture(i)
	})
	if !errors.Is(err, io.ErrUnexpectedEOF) {
		t.Fatal(err)
	}
	absent(t)
}

func TestLateCollision(t *testing.T) {
	t.Chdir(t.TempDir())
	b, err := prepare(4, fixture)
	if err != nil {
		t.Fatal(err)
	}
	absent(t)
	if err := os.Mkdir("result", 0700); err != nil {
		t.Fatal(err)
	}
	var receipt bytes.Buffer
	if err := b.commit(&receipt); !errors.Is(err, os.ErrExist) || receipt.Len() != 0 {
		t.Fatalf("err=%v receipt=%q", err, receipt.String())
	}
	if entries, err := os.ReadDir("result"); err != nil || len(entries) != 0 {
		t.Fatalf("occupied directory changed: %v %v", entries, err)
	}
}

func TestLostReceipt(t *testing.T) {
	t.Chdir(t.TempDir())
	b, err := prepare(1, fixture)
	if err != nil {
		t.Fatal(err)
	}
	reader, writer := io.Pipe()
	reader.Close()
	if err := b.commit(writer); !errors.Is(err, io.ErrClosedPipe) {
		t.Fatal(err)
	}
	// No receipt arrived, but a retry must not replace the committed batch.
	other, err := prepare(2, fixture)
	if err != nil {
		t.Fatal(err)
	}
	if err := other.commit(io.Discard); !errors.Is(err, os.ErrExist) {
		t.Fatal(err)
	}
	got, err := os.ReadFile("result/job-00")
	if err != nil || !bytes.Equal(got, []byte{0, 0, 255}) {
		t.Fatalf("got %q, %v", got, err)
	}
}

func TestInputBounds(t *testing.T) {
	t.Chdir(t.TempDir())
	for _, args := range []string{"", "21 ok 1", "0 ok 1", "1 ok 9", "1 ok 0", "1 other 1", "1 ok 1 other", "1 ok 1 gate extra"} {
		if run(strings.Fields(args)) == nil {
			t.Fatalf("accepted %q", args)
		}
	}
	if entries, err := os.ReadDir("."); err != nil || len(entries) != 0 {
		t.Fatalf("invalid inputs created files: %v %v", entries, err)
	}
}
