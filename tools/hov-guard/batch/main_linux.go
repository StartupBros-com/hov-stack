// Offline fixture only. The benchmark owns a fresh working directory, including
// any abandoned stages. Only trusted CLI arguments select the authority and
// its databases; requests never select commands or output paths.
package main

import (
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strconv"
	"time"
)

func run(args []string) error {
	if len(args) > 0 && (args[0] == "start" || args[0] == "resume") {
		return runRestart(args)
	}
	var op *operation
	prepared := len(args) > 0 && args[0] == "prepared"
	if len(args) > 0 && (args[0] == "attempt" || args[0] == "observe" || args[0] == "guarded" || prepared) {
		var err error
		op, err = parseOperation(args)
		if err != nil {
			return err
		}
		args = args[2:5]
	}
	if len(args) != 3 && (len(args) != 4 || args[3] != "gate") {
		return fmt.Errorf("expected COUNT ok|large|fail WRITER [gate]")
	}
	count, err := strconv.Atoi(args[0])
	if err != nil || count < 1 || count > 20 {
		return fmt.Errorf("expected 1..20 jobs")
	}
	writer, err := strconv.Atoi(args[2])
	if err != nil || writer < 1 || writer > 8 {
		return fmt.Errorf("expected writer 1..8")
	}
	size := 4096
	switch args[1] {
	case "large":
		size = 256 << 10
	case "ok", "fail":
	default:
		return fmt.Errorf("unknown workload")
	}

	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	produce := func(i int) ([]byte, error) {
		number := strconv.Itoa(writer*100 + i)
		if i == count-1 && args[1] == "fail" {
			// GNU printf emits bytes AND exits nonzero on this conversion.
			number = "bad"
		}
		return printJob(ctx, fmt.Sprintf("%%0%dd\\0", size-1), number)
	}
	if op != nil {
		if args[0] != strconv.Itoa(count) || args[2] != strconv.Itoa(writer) {
			return fmt.Errorf("expected canonical count and writer")
		}
		if prepared || op.observe {
			status := "unknown"
			if prepared && op.prepared(count, size) {
				status = "prepared"
			} else if !prepared && op.matches(count, size) {
				status = "applied"
			}
			_, err := fmt.Println(status)
			return err
		}
		return op.attempt(count, produce, os.Stdout)
	}
	staged, err := prepare(count, produce)
	if err != nil {
		return err
	}
	if len(args) == 4 {
		if err := barrier(); err != nil {
			return err
		}
	}
	return staged.commit(os.Stdout)
}

const printfPath = "/usr/bin/printf"

func printJob(ctx context.Context, format, number string) ([]byte, error) {
	cmd := exec.CommandContext(ctx, printfPath, format, number)
	cmd.Env = []string{"LC_ALL=C"}
	cmd.Stderr = os.Stderr
	cmd.WaitDelay = time.Second
	return cmd.Output()
}

// Test barrier: the driver can interrupt the child or release it with '!'.
func barrier() error {
	if _, err := fmt.Println("ready"); err != nil {
		return err
	}
	var token [1]byte
	if _, err := io.ReadFull(os.Stdin, token[:]); err != nil || token[0] != '!' {
		return fmt.Errorf("publication cancelled")
	}
	return nil
}

func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
