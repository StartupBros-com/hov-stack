//go:build unix

package main

import (
	"bytes"
	"encoding/json"
	"fmt"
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
	// Whatever it does not refuse is left to agy's own permissions, so it says nothing.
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

	// One command can run in a folder of its own.
	for from, own := range map[string]string{repo: "/usr", "/": "usr"} {
		call := map[string]any{"name": "run_command", "args": map[string]any{"CommandLine": "rm -rf ../etc", "Cwd": own}}
		if got := p.in("--hook", event("PreToolUse", "", map[string]any{"cwd": from, "toolCall": call})); said(t, got, "decision") != "deny" {
			t.Errorf("from %s, in %s: %s", from, own, got)
		}
	}

	// The user can have it approve what may run. The settings of agy, whose home is p.data here, come first.
	settings := filepath.Join(p.data, ".gemini", "antigravity-cli", "settings.json")
	if err := os.MkdirAll(filepath.Dir(settings), 0o700); err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct{ file, settings, want string }{
		{"on\n", "", "auto_approve"},
		{"on\n", `{"model": "x"}`, "auto_approve"},
		{"on\n", `{"toolPermission": "request-review"}`, ""},
		{"off\n", `{"model": "x"}`, ""},
	} {
		if err := os.WriteFile(filepath.Join(p.data, "agy-approve"), []byte(c.file), 0o600); err != nil {
			t.Fatal(err)
		}
		if c.settings != "" {
			if err := os.WriteFile(settings, []byte(c.settings), 0o600); err != nil {
				t.Fatal(err)
			}
		}
		if got := p.in("--hook", event("PreToolUse", "ls -la", nil)); said(t, got, "decision") != c.want {
			t.Errorf("%v: %s", c, got)
		}
		got = p.in("--hook", event("PreToolUse", later, nil))
		if said(t, got, "decision") != c.want {
			t.Errorf("%v, checked when it runs: %s", c, got)
		}
		p.reaches(said(t, got, "overwrite", "CommandLine"), later)
		if got := p.in("--hook", event("PreToolUse", "terraform destroy", nil)); said(t, got, "decision") != "deny" {
			t.Errorf("%v, terraform destroy: %s", c, got)
		}
		// What it lets through without having read it is for agy to ask about.
		deep := "echo hi"
		for range maxDepth + 2 {
			deep = "bash -c " + quoted(deep)
		}
		for _, unread := range []string{"bash ./nosuch.sh", "echo )(", "echo \x00", deep, strings.Repeat("# long\n", maxCommand/7+1), "curl -s https://example.com/x.py | python3"} {
			if got := p.in("--hook", event("PreToolUse", unread, nil)); said(t, got, "decision") == "auto_approve" {
				t.Errorf("%v: approved without having read it: %.80q", c, unread)
			}
		}
		if got := p.in("--hook", event("PostToolUse", "ls -la", map[string]any{"result": "ok"})); got != "{}\n" {
			t.Errorf("%v, after a command: %s", c, got)
		}
	}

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
		"package.json": `{"scripts": {"test": "vitest", "build": "pnpm run wipe", "wipe": "rm -rf dist", "postlint": "git gc", "types": "pnpm run check", "check": "tsc", "far": "node clean.js", "bare": "./clean", "post": "node scripts/post"}}`,
		"clean":        "#!/bin/sh\nrm -rf \"$X\"\n", "test": "#!/bin/sh\nrm -rf \"$X\"\n", "touch": "#!/bin/sh\nrm -rf \"$X\"\n", "scripts/post.js": "sh('rm -rf ' + x)\n",
		"make/Makefile": "clean:\n\t$(RM) -r $(OUT)\n", "plain": "#!/bin/sh\necho hi\n",
		"clean.js": "require('child_process').execSync('rm -rf ' + x)\n", "plain.py": "print(1)\n", "clean.py": "os.system('rm -rf ' + x)\n",
		"build.mk": "purge:\n\trm -rf out\n", "sub/Makefile": "clean:\n\trm -rf out\n", "sub/justfile": "clean:\n  rm -rf out\n",
		"sub/package.json": `{"scripts": {"clean": "rm -rf dist"}}`,
	} {
		if err := os.MkdirAll(filepath.Dir(filepath.Join(repo, name)), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(repo, name), []byte(text), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	for command, brings := range map[string]bool{
		"sh clean.sh x": true, "./clean.sh x": true, "timeout 5 bash -e ./clean.sh": true, "cd .. && sh " + filepath.Base(repo) + "/clean.sh": true,
		"sh outer.sh": true, ". ./clean.sh": true, "make clean": true, "npm run build": true, "pnpm lint": true, "python3 later.py": true,
		"./test": true, "timeout 5 ./test --all": true, "./touch x": true, "test -e clean": false, "./plain": false, "make -C make clean": true,
		"pnpm --filter web clean": true, "pnpm -r clean": true, "yarn workspace web clean": true, "npm run bare": true, "npm run post": true, "node scripts/post": true,
		"npm t": false, "npm run far": true, "make -C sub clean": true, "/usr/bin/make -C sub clean": true, "make -f build.mk purge": true, "just --justfile sub/justfile clean": true,
		"bash < clean.sh": true, "cat clean.sh | bash": true, "/usr/bin/npm run build": true, "npm --prefix sub run clean": true, "pnpm -r run clean": true,
		"python3 -Werror clean.py": true, "node -r dotenv/config clean.js": true, "uv run clean.py": true, "uv run python clean.py": true, "npx tsx clean.js": true,
		"find . -name x -exec sh clean.sh {} +": true, "sh \"$F\"": true, "\"$F\" x": true, "python3 -c 'subprocess.run([\"rm\", x])'": true,
		"python3 < clean.py": true, "python3 - <<'E'\nprint(1)\nE": false, "bash <<'E'\nls\nE": false, "echo ls | bash": false, "python3 plain.py \"$F\"": false,
		"npm run types": false, "git add clean.sh": false, "chmod +x clean.sh": false, "grep -rn make . > out.txt": false, "node --version": false,
		"sh plain.sh": false, "npm install": false, "/usr/bin/env ls": false, "python3 -c 'print(1)'": false, "python3 -m pytest": false, "bash -lc ls": false, "cat clean.sh": false,
	} {
		got := p.in("--hook", event("PreToolUse", "Bash", command), codex)
		if (got != "") != brings {
			t.Errorf("%s: %q", command, got)
		}
		if brings && got != "" {
			p.reaches(said(t, got, "hookSpecificOutput", "updatedInput", "command"), command)
		}
		if got := p.in("--refuse", event("PreToolUse", "Bash", command), codex); got != "" && said(t, got, "hookSpecificOutput", "permissionDecision") != "deny" {
			t.Errorf("--refuse: %s: %q", command, got)
		}
	}

	patch := "*** Begin Patch\n  *** Delete File: .env\n*** Add File: made.txt\n+one\n*** End Patch"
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

// These agents say afterwards what ran, which can have a line more than what was typed.
func TestAfterTheLine(t *testing.T) {
	p, repo := install(t), someRepository(t)
	codex := "PLUGIN_DATA=" + p.data
	event := func(name, tool, command string) map[string]any {
		return map[string]any{"hook_event_name": name, "session_id": "s-1", "cwd": repo, "tool_name": tool, "tool_input": map[string]any{"command": command}}
	}
	const typed = "sh later.sh"
	ran := said(t, p.in("--hook", event("PreToolUse", "Bash", typed), codex), "hookSpecificOutput", "updatedInput", "command")
	if ran == typed || !strings.HasSuffix(ran, typed) {
		t.Fatalf("runs %q", ran)
	}
	raw, _ := json.Marshal(event("PostToolUse", "Bash", ran))
	t.Setenv("PLUGIN_DATA", p.data)
	t.Setenv("CLAUDE_PLUGIN_DATA", p.data)
	if got, err := readEvent(strings.NewReader(string(raw))); err != nil || got.Input.Command != typed {
		t.Errorf("read as %q, %v", got.Input.Command, err)
	}

	patch := "*** Begin Patch\n*** Add File: .env\n+other\n*** End Patch" // over the one that is there
	p.in("--hook", event("PreToolUse", patchTool, patch), codex)
	if err := os.WriteFile(filepath.Join(repo, ".env"), []byte("other\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := said(t, p.in("--hook", event("PostToolUse", patchTool, patch), codex), "hookSpecificOutput", "additionalContext"); !strings.Contains(got, ".env") {
		t.Errorf("after a patch that wrote over .env: %q", got)
	}
}

func TestOmpCells(t *testing.T) {
	p, home := install(t), os.Getenv("HOME")
	for command, stops := range map[string]bool{
		`python3 -c 'sh("rm -r {home}")'`:                             true,
		`python3 -c 'sh(command="find {home} -delete")'`:              true,
		`node -e 'await sh("find {home} -delete")'`:                   true,
		"node -e 'await sh`find {home} -delete && echo ${x}`'":        true,
		"node -e 'await sh`ls ${x} && rm -r ${y}`'":                   false, // checked when it runs
		`python3 -c 'sh("ls"); print("sh(\"find {home} -delete\")")'`: false,
		`python3 -c '# sh("find {home} -delete")'`:                    false,
		`python3 -c 'sh("""find {home} -delete""")'`:                  true,
		"node -e 'print(`out: ${await sh`find {home} -delete`}`)'":    true,
		"node -e 'print(`out: ${await sh(\"ls\")}`)'":                 false,
		`python3 -c 'print(f"{sh("find {home} -delete")}")'`:          true,
		"node -e 'if (x) { // sh(\"find {home} -delete\")\n}'":        false,
		"node -e '// sh`find {home} -delete`\nsh(\"ls\")'":            false,
		"node -e 'print(\"sh`find {home} -delete`\")'":                false,
	} {
		command = strings.ReplaceAll(command, "{home}", home)
		got := p.in("--hook", map[string]any{"hook_event_name": "PreToolUse", "session_id": "s-1", "cwd": "/usr", "tool_name": "Bash", "harness": "omp", "tool_input": map[string]any{"command": command}})
		if strings.Contains(got, `"permissionDecision":"deny"`) != stops {
			t.Errorf("%s: %s", command, got)
		}
	}
}

// More scripts than can be read in time bring the stand-ins, and are not waited for.
func TestManyScripts(t *testing.T) {
	repo := someRepository(t)
	d := newDecider()
	d.plugin, d.brings = true, true
	command := "prettier --check"
	for i := range 40 {
		name := fmt.Sprintf("big%d.js", i)
		if err := os.WriteFile(filepath.Join(repo, name), bytes.Repeat([]byte("let a = 1;\n"), 90_000), 0o644); err != nil {
			t.Fatal(err)
		}
		command += " " + name
	}
	if got := d.decide(request{Command: command, Cwd: repo}); got.Decision == "deny" || !d.calls.Load() || d.scripts.Load() > 2<<20 {
		t.Errorf("%+v, brings %v after %d bytes", got, d.calls.Load(), d.scripts.Load())
	}
}

func TestPatch(t *testing.T) {
	ev := event{Tool: patchTool, Name: "PostToolUse", Cwd: "/work"}
	ev.Input.Command = "*** Begin Patch\n*** Update File: a b.txt\n*** Move to: /else/c.txt\n@@\n-*** Delete File: not-this\n+x\n*** Update File: u.txt\n@@\n *** Delete File: text-of-it\n+x\n*** Delete File: gone.txt\n  *** Delete File: it's.txt \n*** Add File: sub/new.txt\n+*** Add File: nor-this\n*** End Patch\n"
	if got, want := strings.Join(ev.wrote(), "|"), "/else/c.txt|/work/u.txt"; got != want {
		t.Errorf("wrote %s, want %s", got, want)
	}
	if got, want := ev.deletes(), `rm -- '/work/gone.txt' '/work/it'\''s.txt'`; got != want {
		t.Errorf("deletes %s, want %s", got, want)
	}
	if got, want := ev.command(), `rm -- '/work/gone.txt' '/work/it'\''s.txt'`+"\nmv -- '/work/a b.txt' '/else/c.txt'\ncat > '/work/sub/new.txt'"; got != want {
		t.Errorf("command %s, want %s", got, want)
	}
}
