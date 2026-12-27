//go:build unix

package main

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/spare"
)

// in runs the hook as another agent does, which gives it no file for the shells to load.
func (p installed) in(mode string, ev map[string]any, env ...string) string {
	p.t.Helper()
	in, err := json.Marshal(ev)
	if err != nil {
		p.t.Fatal(err)
	}
	cmd := exec.Command(p.program, mode)
	cmd.Stdin = strings.NewReader(string(in))
	cmd.Env = append(os.Environ(), "CLAUDE_PLUGIN_DATA="+p.data, "PLUGIN_DATA=", "CLAUDE_ENV_FILE=", "PATH="+p.path, "HOME="+p.data, "HOV_GUARD_RM=",
		"XDG_STATE_HOME="+p.data+"/state", spare.Switch+"="+p.data+"/copies")
	cmd.Env = append(cmd.Env, env...)
	out, err := cmd.Output()
	if err != nil {
		p.t.Fatalf("%s %v: %v", mode, ev, err)
	}
	return string(out)
}

func said(t *testing.T, text string, names ...string) string {
	t.Helper()
	var at any
	if err := json.Unmarshal([]byte(text), &at); err != nil {
		t.Fatalf("not JSON: %q", text)
	}
	for _, name := range names {
		inside, _ := at.(map[string]any)
		at = inside[name]
	}
	word, _ := at.(string)
	return word
}

// someRepository has an .env that Git does not hold.
func someRepository(t *testing.T) string {
	t.Helper()
	repo := workshop(t)
	for name, text := range map[string]string{".gitignore": ".env\n", ".env": "KEY=1\n"} {
		if err := os.WriteFile(filepath.Join(repo, name), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	for _, args := range [][]string{{"init", "-q"}, {"add", ".gitignore"}, {"-c", "user.name=a", "-c", "user.email=a@example.com", "commit", "-qm", "one"}} {
		if out, err := exec.Command("git", append([]string{"-C", repo}, args...)...).CombinedOutput(); err != nil {
			t.Fatalf("git %v: %v %s", args, err, out)
		}
	}
	return repo
}

// reaches checks that the command an agent runs in place of the typed one starts with a line
// after which rm is this program.
func (p installed) reaches(command, typed string) (first string) {
	p.t.Helper()
	first, ok := strings.CutSuffix(command, "\n"+typed)
	cmd := exec.Command("bash", "-c", first+"\ntype -P rm")
	cmd.Env = append(os.Environ(), "PATH=/usr/bin:/bin")
	out, err := cmd.Output()
	if err != nil {
		p.t.Fatalf("%q: %v", command, err)
	}
	if real, err := filepath.EvalSymlinks(strings.TrimSpace(string(out))); !ok || err != nil || !strings.HasSuffix(real, "/1.0.0/hov-guard") {
		p.t.Errorf("%q: its rm is %s, %v", command, out, err)
	}
	return first
}

func TestAgy(t *testing.T) {
	p, repo := install(t), someRepository(t)
	event := func(name, command string, more map[string]any) map[string]any {
		ev := map[string]any{"hookEventName": name, "conversationId": "c-1", "rootConversationId": "c-1", "cwd": repo, "lastUserInput": "rm -rf /",
			"toolCall": map[string]any{"name": "run_command", "args": map[string]any{"CommandLine": command, "WaitMsBeforeAsync": 5000}}}
		for key, value := range more {
			ev[key] = value
		}
		return ev
	}
	if got := p.in("--session-start", event("SessionStart", "", nil)); got != "" {
		t.Errorf("session start: %q", got)
	}
	got := p.in("--hook", event("PreToolUse", "terraform destroy", nil))
	if said(t, got, "decision") != "deny" || said(t, got, "reason") == "" {
		t.Errorf("terraform destroy: %s", got)
	}
	// Whatever it does not refuse is left to agy's own permissions, so it never says "allow".
	for _, ev := range []map[string]any{
		event("PreToolUse", "ls -la", nil),
		event("PreToolUse", "", map[string]any{"toolCall": map[string]any{"name": "read_file", "args": map[string]any{"Path": "/etc/hosts"}}}),
		event("PostToolUse", "ls -la", map[string]any{"result": "Command exited with code 0."}),
	} {
		if got := p.in("--hook", ev); got != "{}\n" {
			t.Errorf("%v: %q", ev, got)
		}
	}
	const later = `rm -rf "$(cat target)"` // what it removes is known only when it runs
	got = p.in("--hook", event("PreToolUse", later, nil))
	if said(t, got, "decision") != "" {
		t.Errorf("decided on a command that is checked when it runs: %s", got)
	}
	p.reaches(said(t, got, "overwrite", "CommandLine"), later)

	remove := "python3 -c \"import os; os.remove('.env')\""
	p.in("--hook", event("PreToolUse", remove, nil))
	if err := os.Remove(filepath.Join(repo, ".env")); err != nil {
		t.Fatal(err)
	}
	got = said(t, p.in("--hook", event("PostToolUse", remove, map[string]any{"result": "Command exited with code 0.\n"})), "overwriteResult")
	if !strings.HasPrefix(got, "Command exited with code 0.\n\nhov-guard: ") || !strings.Contains(got, ".env") {
		t.Errorf("after the loss of .env: %q", got)
	}
}

func TestCodex(t *testing.T) {
	p, repo := install(t), someRepository(t)
	codex := "PLUGIN_DATA=" + p.data
	event := func(name, tool, command string) map[string]any {
		return map[string]any{"hook_event_name": name, "session_id": "s-1", "turn_id": "t-1", "cwd": repo, "tool_name": tool, "tool_input": map[string]any{"command": command}, "tool_response": ""}
	}
	if got := p.in("--session-start", map[string]any{"hook_event_name": "SessionStart", "session_id": "s-1", "cwd": repo}, codex); got != "" {
		t.Errorf("session start: %q", got)
	}
	const later = `rm -r "$(cat target)"`
	got := p.in("--hook", event("PreToolUse", "Bash", later), codex)
	if said(t, got, "hookSpecificOutput", "permissionDecision") != "allow" { // Codex takes a new command with no other word
		t.Fatalf("%s: %s", later, got)
	}
	// Codex holds a command against the user's own rules only while it has nothing to fill in.
	if first := p.reaches(said(t, got, "hookSpecificOutput", "updatedInput", "command"), later); strings.Contains(first, "$") {
		t.Errorf("the line put in front: %q", first)
	}
	if got := p.in("--hook", event("PreToolUse", "Bash", "PATH=/bin:$PATH; "+later), codex); said(t, got, "hookSpecificOutput", "permissionDecision") != "deny" {
		t.Errorf("let through a command that moves the stand-in: %s", got)
	}
	if got := p.in("--hook", event("PreToolUse", "Bash", "ls -la"), codex); got != "" {
		t.Errorf("ls: %q", got)
	}
	// Claude Code runs a command as it was typed.
	if got := p.in("--hook", event("PreToolUse", "Bash", later)); said(t, got, "hookSpecificOutput", "permissionDecision") != "deny" {
		t.Errorf("with no stand-in in Claude Code: %s", got)
	}

	// So is a script: what it removes is checked when it runs, like one that is not there yet.
	for name, text := range map[string]string{
		"clean.sh": "rm -rf \"$1\"\n", "outer.sh": "sh clean.sh\n", "plain.sh": "echo rmdir\n", "Makefile": "clean:\n\trm -rf out\n",
		"package.json": `{"scripts": {"test": "vitest", "build": "pnpm run wipe", "wipe": "rm -rf dist", "postlint": "git gc"}}`,
	} {
		if err := os.WriteFile(filepath.Join(repo, name), []byte(text), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	for command, brings := range map[string]bool{
		"sh clean.sh x": true, "./clean.sh x": true, "timeout 5 bash -e ./clean.sh": true, "cd .. && sh " + filepath.Base(repo) + "/clean.sh": true,
		"sh outer.sh": true, ". ./clean.sh": true, "make clean": true, "npm run build": true, "pnpm lint": true, "python3 later.py": true,
		"sh plain.sh": false, "npm test": false, "npm install": false, "/usr/bin/env ls": false, "python3 -c 'print(1)'": false, "python3 -m pytest": false, "bash -lc ls": false, "cat clean.sh": false,
	} {
		got := p.in("--hook", event("PreToolUse", "Bash", command), codex)
		if (got != "") != brings {
			t.Errorf("%s: %q", command, got)
		}
		if brings && got != "" {
			p.reaches(said(t, got, "hookSpecificOutput", "updatedInput", "command"), command)
		}
	}

	patch := "*** Begin Patch\n*** Delete File: .env\n*** Add File: made.txt\n+one\n*** End Patch"
	if got := p.in("--hook", event("PreToolUse", patchTool, patch), codex); got != "" {
		t.Errorf("a patch: %q", got)
	}
	if err := os.Remove(filepath.Join(repo, ".env")); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(repo, "made.txt"), []byte("one\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if got := said(t, p.in("--hook", event("PostToolUse", patchTool, patch), codex), "hookSpecificOutput", "additionalContext"); !strings.Contains(got, ".env") || strings.Contains(got, "made.txt") {
		t.Errorf("after a patch that deleted .env: %q", got)
	}
}

func TestPatched(t *testing.T) {
	ev := event{Tool: patchTool, Name: "PostToolUse", Cwd: "/work"}
	ev.Input.Command = "*** Begin Patch\n*** Update File: a b.txt\n*** Move to: /else/c.txt\n@@\n-*** Delete File: not-this\n+x\n*** Delete File: it's.txt\n*** Add File: sub/new.txt\n+*** Add File: nor-this\n*** End Patch\n"
	if got, want := strings.Join(ev.wrote(), "|"), "/work/a b.txt|/else/c.txt|/work/sub/new.txt"; got != want {
		t.Errorf("wrote %s, want %s", got, want)
	}
	if got, want := ev.deletes(), `rm -- '/work/it'\''s.txt'`; got != want {
		t.Errorf("deletes %s, want %s", got, want)
	}
}
