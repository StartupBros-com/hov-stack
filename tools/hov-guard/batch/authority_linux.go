package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"time"
)

// Only the guarded fixture uses this path. Its sole release signal is the
// current child process's committed reply, never a token read from stdin.
type authority struct {
	id, binary, db, witness string
}

func (a authority) dispatch() error {
	observer, err := os.Executable()
	if err != nil {
		return err
	}
	if _, err := fmt.Println("ready"); err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, a.binary, "authority", "dispatch", a.db, a.witness,
		"--observer", observer, "--expect", a.id)
	cmd.Env = []string{"LC_ALL=C"}
	cmd.Stdin = os.Stdin
	cmd.WaitDelay = time.Second
	var diagnostics bytes.Buffer
	cmd.Stderr = &diagnostics
	out, err := cmd.Output()
	if err != nil || diagnostics.Len() != 0 || ctx.Err() != nil {
		return fmt.Errorf("dispatch unavailable; check authority status")
	}
	var reply struct {
		Version     int    `json:"version"`
		Advisory    bool   `json:"advisory"`
		Outcome     string `json:"outcome"`
		OperationID string `json:"operation_id"`
	}
	if json.Unmarshal(out, &reply) != nil || reply.Version != 1 || !reply.Advisory {
		return fmt.Errorf("invalid fixture response")
	}
	if reply.Outcome != "dispatch_once" || reply.OperationID != a.id {
		return fmt.Errorf("publication withheld: %s", reply.Outcome)
	}
	return nil
}
