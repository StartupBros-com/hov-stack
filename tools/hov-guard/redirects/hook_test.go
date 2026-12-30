//go:build unix

package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/spare"
)

// installed is the program as the plugin has it: fetched into the plugin's data folder,
// started by Claude Code's hooks, on a machine that has kubectl and no other cloud tool.
type installed struct {
	t                  *testing.T
	data, program, env string
	path               string
}

func (p installed) run(mode string, ev map[string]any) (string, error) {
	p.t.Helper()
	in, err := json.Marshal(ev)
	if err != nil {
		p.t.Fatal(err)
	}
	cmd := exec.Command(p.program, mode)
	cmd.Stdin = strings.NewReader(string(in))
	cmd.Env = append(os.Environ(), "CLAUDE_PLUGIN_DATA="+p.data, "PATH="+p.path, "HOME="+p.data, "HOV_GUARD_RM=", "XDG_STATE_HOME="+p.data+"/state", spare.Switch+"="+p.data+"/copies")
	if mode == "--session-start" {
		cmd.Env = append(cmd.Env, "CLAUDE_ENV_FILE="+p.env)
	}
	out, err := cmd.Output()
	return string(out), err
}

// refusal is what the hook tells the agent, "" when the command may run.
func (p installed) refusal(command string) string {
	p.t.Helper()
	out, err := p.run("--hook", map[string]any{"session_id": "s-1", "tool_name": "Bash", "cwd": "/home/user/work", "tool_input": map[string]any{"command": command}})
	if err != nil {
		p.t.Fatalf("%q: %v", command, err)
	}
	if out == "" {
		return ""
	}
	var answer struct {
		Hook struct {
			Event    string `json:"hookEventName"`
			Decision string `json:"permissionDecision"`
			Reason   string `json:"permissionDecisionReason"`
		} `json:"hookSpecificOutput"`
	}
	if err := json.Unmarshal([]byte(out), &answer); err != nil || answer.Hook.Event != "PreToolUse" || answer.Hook.Decision != "deny" || answer.Hook.Reason == "" {
		p.t.Fatalf("%q: not a refusal Claude Code reads: %s", command, out)
	}
	return answer.Hook.Reason
}

func install(t *testing.T) installed {
	t.Helper()
	data := t.TempDir()
	p := installed{t: t, data: data, program: data + "/1.0.0/hov-guard", env: data + "/env/sessionstart-hook-1.sh", path: data + "/tools:/usr/bin:/bin"}
	for _, dir := range []string{"tools", "env"} {
		if err := os.Mkdir(filepath.Join(data, dir), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(data+"/tools/kubectl", []byte("#!/bin/sh\necho reached\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	if out, err := exec.Command("go", "build", "-o", p.program, ".").CombinedOutput(); err != nil {
		t.Fatalf("%v\n%s", err, out)
	}
	return p
}

func TestHook(t *testing.T) {
	p := install(t)
	const later = `rm -rf "$(cat target)"` // what it removes is known only when it runs
	for command, refused := range map[string]bool{
		"ls -la && make test":           false,
		"rm -rf /home/user/work/build":  false,
		"rm -rf /":                      true,
		"kubectl delete namespace shop": true,
		"terraform destroy":             true,
		later:                           true, // the session has no stand-in yet
		// Only this repository has another way to do these.
		"supabase db push": false,
		"psql \"$DATABASE_URL\" -f supabase/migrations/20260101000000_init.sql": false,
	} {
		if got := p.refusal(command); (got != "") != refused {
			t.Errorf("%s: %q", command, got)
		}
	}
	for _, ev := range []map[string]any{
		{"tool_name": "Read", "tool_input": map[string]any{"command": "rm -rf /"}},
		{"tool_name": "Bash", "tool_input": map[string]any{}},
	} {
		if out, err := p.run("--hook", ev); out != "" || err != nil {
			t.Errorf("%v: %q %v", ev, out, err)
		}
	}
	bad := exec.Command(p.program, "--hook")
	bad.Stdin = strings.NewReader("{")
	if bad.Run() == nil {
		t.Error("an event that cannot be read passed for one that was checked")
	}

	if out, err := p.run("--session-start", map[string]any{"session_id": "s-1"}); err != nil {
		t.Fatalf("%s %v", out, err)
	}
	if got := p.refusal(later); got != "" {
		t.Errorf("refused, though the stand-in checks it: %s", got)
	}
	if p.refusal("PATH=/bin:$PATH; "+later) == "" {
		t.Error("let through a command that moves the stand-in")
	}
	for _, first := range []string{"alias rm=/bin/rm; ", "if enable -f x y; then :; fi; ", "eval 'hash -p /bin/rm rm'; ", "export PATH=/bin; ",
		"BASH_CMDS[rm]=/bin/rm; ", "BASH_ALIASES[rm]=/bin/rm; ", "X=1 hash -p /bin/rm rm; ", "builtin hash -p /bin/rm rm; ", "rm() { /bin/rm \"$@\"; }; ",
		"export PATH=\"/bin:$PATH\"; ", "read -r PATH </tmp/p; ", "for PATH in /bin; do :; done; ", "PATH=$OTHER:$PATH; ", "unset PATH; ",
		`export "PATH=/x:$PATH"; `, `declare "PATH=/x"; `, `printf -v "PATH" /x; `, "declare -n p=PATH; p=/x; ", "x=PATH; export $x=/x; ",
		"trap 'PATH=/x' DEBUG; set -T; ", `source /dev/stdin <<<"PATH=/x"; `, "source /dev/stdin <<'X'\nPATH=/x\nX\n",
		`\hash -p /x/rm rm; `, "'hash' -p /x/rm rm; ", `builtin "hash" -p /x/rm rm; `, "printf -v BASH_CMDS[rm] /x/rm; ", "read BASH_CMDS[rm] </tmp/p; ",
		`x="PATH=/x"; export "$x"; `, `x="PATH=/x"; declare -g "$x"; `, `x=$(echo PATH=/x); export "$x"; `, `c="export PATH=/x:$PATH"; eval "$c"; `, `c="hash -p /x/rm rm"; eval "$c"; `,
		"cat >/tmp/e <<'E'\nexport PATH=/x\nE\n. /tmp/e; ", `printf "PATH=/x\n" >/tmp/e; source /tmp/e; `, "p='PATH=/x'; source <(echo \"$p\"); ", `f() { export "$1=$2"; }; f PATH /x; `,
		"command -p hash -p /x/rm rm; ", "command -- hash -p /x/rm rm; ", "builtin -- hash -p /x/rm rm; ", "h=hash; $h -p /x/rm rm; ", "h=$(echo hash); $h -p /x/rm rm; ", "{hash,-p,/x/rm,rm}; ",
		`mapfile -t -C "hash -p /x/rm rm #" -c1 a </tmp/p; `, "command -- printf -v PATH /x; ", "command -p read PATH </tmp/p; ", `for v in PATH; do printf -v "$v" /x; done; `, `v=$(echo PATH); printf -v "$v" /x; `,
		`env() { export "$@"; }; env PATH=/x; `, `sh() { export "$@"; }; sh PATH=/x; `, `function bash { export "$@"; }; bash PATH=/x; `, `cp /bin/rm "$HOME/d/rm"; PATH="$HOME/d:$PATH"; `,
		"while read -r v; do export \"$v\"; done < <(echo PATH=/x); ", `read -r v <<<"PATH=/x"; export "$v"; `, "xargs -I{} sh -c 'hash -p /x/rm rm; rm -rf {}' </tmp/p; ", "bash <<'X'\nhash -p /x/rm rm\nrm a\nX\n",
		"$(echo export PATH=/x); ", "`echo export PATH=/x`; ", "command $(echo export PATH=/x); ", "n=r; $(echo hash -p /x ${n}m); ", "read -r c < <(echo export PATH=/x); $c; ", "echo export PATH=/x >f; read -r c <f; $c; ",
		`trap "$(echo export PATH=/x)" DEBUG; `, "declare -n r=$(echo PATH); r=/x; ", "local PATH; PATH+=/x; ", "local PATH+=/x; ", "declare PATH+=/x; ", "typeset PATH; ", `$'export' PATH=/x; `, `$"export" PATH=/x; `, `$'printf' -v PATH /x; `,
		"printf `echo -v` PATH /x; ", "printf {-v,PATH,/x}; ", "n=r; : >${h:=hash}; $h -p /x ${n}m; ", "n=r; PATH+=${h:=hash}; $h -p /x ${n}m; ", `HOME=/tmp/other; PATH="$HOME/go/bin:$PATH"; `, `cp "$(command -v rm)" "$HOME/new/"; PATH="$HOME/new:$PATH"; `, `c=$(echo export PATH=); $c/x; `,
		`command export "$(echo PATH=/x)"; `, `\export "$(echo PATH=/x)"; `, `set -- export x; "$@/y" PATH=/x; `, `busybox --install -s /tmp/bb; export PATH="/tmp/bb:$PATH"; `, "compgen -V PATH abc; ", "wait -p PATH; ", "exec {PATH}>f; ", "x=export; $x PATH=/x; ", "noglob export PATH=/x; ", "print -v PATH /x; ",
		"echo $(hash -p /x/rm rm; true); ", "PATH=/x make; ", `[ -n "$(PATH=/x; true)" ]; `,
		`command export PATH=/x; `, `builtin export "PATH=/x:$PATH"; `, "eval 'PATH=/x'; ", "bash -c 'PATH=/x rm a'; "} {
		if p.refusal(first+later) == "" {
			t.Errorf("let through a command that starts with %s", first)
		}
	}
	for _, first := range []string{"cmake --enable-shared . && ", "echo $PATH; ", "systemctl --user enable x; ",
		"git commit -m \"fix (hash) lookup\"; ", "export PATH=\"$HOME/go/bin:$PATH\"; ", "echo \"see the PATH docs\"; ", "PATH+=:/opt/x; ", "export PATH=\"$PATH:/usr/bin\"; ",
		"export PATH; ", "bash -c 'echo \"$PATH\"'; ", "grep -c PATH .env; ", "env PATH=/x true; ", "bash -c 'PATH=/x true'; ", "hash=$(git rev-parse HEAD); echo $hash; ", `echo "commit hash $(git rev-parse HEAD)"; `, "[[ $out == *hash* ]] && echo bad; ", "case $k in hash) echo;; esac; ", `"$HOME/bin/tool" --hash a; `, `sha256sum a > "hash-$(date +%F).txt"; `,
		"make # enable the hash check\n", "sha256sum a > a.hash; ", "python3 - <<'P'\np.enable()\nP\n",
		"trap 'rm -f a' EXIT; git log --grep hash; ", `out=$(grep -c "PATH" .env); `, `printf "%s\n" "PATH $x"; `, `if [ -z "$PATH" ]; then echo "no PATH"; fi; `,
		"env -i PATH=\"$N:/usr/bin\" node a.js; ",
		"run() { env -i PATH=/x HOME=/tmp/h node \"$@\"; }; run a.js; ", "ffmpeg -i a.wav -f streamhash -hash sha256 a.txt; ", "python3 -c 'import cProfile; p=cProfile.Profile(); p.enable()'; ",
		"cat >run.sh <<'X'\nexport PATH=/x\nX\n", "trap 'echo done' EXIT; "} {
		if got := p.refusal(first + later); got != "" {
			t.Errorf("%s: %s", first, got)
		}
	}
	// What this parser cannot read is no reason to refuse where the stand-in is in place.
	for _, command := range []string{"echo ${(f)x}", "declare -A m=([a b]=1)"} {
		if got := p.refusal(command); got != "" {
			t.Errorf("%s: %s", command, got)
		}
	}
	// After an update the session still has the links it started with.
	standIn := filepath.Join(p.data, "sessions/s-1/bin/rm")
	earlier := filepath.Join(p.data, "0.0.1/hov-guard")
	program, _ := os.ReadFile(p.program)
	if err := errors.Join(os.Mkdir(filepath.Dir(earlier), 0o755), os.WriteFile(earlier, program, 0o755), os.Remove(standIn), os.Symlink(earlier, standIn)); err != nil {
		t.Fatal(err)
	}
	if got := p.refusal(later); got != "" {
		t.Errorf("refused after an update: %s", got)
	}
	// A new file has nothing to erase, and one that is there does.
	if got := p.refusal("cd " + p.data + " && echo A=1 > .env"); got != "" {
		t.Errorf("a new .env: %s", got)
	}
	if err := os.WriteFile(p.data+"/.env", []byte("KEY=1"), 0o600); err != nil {
		t.Fatal(err)
	}
	if p.refusal("cd "+p.data+" && echo A=1 > .env") == "" {
		t.Error("let a write over .env through")
	}
	if p.refusal("rm -rf /") == "" {
		t.Error("let rm -rf / through")
	}
	// Another plugin's variables, loaded by the same shells.
	other := filepath.Join(filepath.Dir(p.env), "sessionstart-hook-2.sh")
	for text, refused := range map[string]bool{
		"export PATH=\"$PATH:/usr/bin\"\n": false,
		"export PATH=\"/bin:$PATH\"\n":     true,
	} {
		if err := os.WriteFile(other, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := p.refusal(later); (got != "") != refused {
			t.Errorf("with %q: %q", text, got)
		}
	}
	os.Remove(other)
	if err := os.WriteFile(p.env, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if p.refusal(later) == "" {
		t.Error("counted on a stand-in the session no longer has")
	}
}

func TestSessionStart(t *testing.T) {
	p := install(t)
	if err := os.WriteFile(p.env, []byte("export KEPT=yes"), 0o600); err != nil {
		t.Fatal(err)
	}
	start := func(session string) error {
		_, err := p.run("--session-start", map[string]any{"session_id": session})
		return err
	}
	for range 2 { // started, then resumed
		if err := start("s-1"); err != nil {
			t.Fatal(err)
		}
	}
	text, _ := os.ReadFile(p.env)
	if strings.Count(string(text), "export PATH=") != 1 || !strings.HasPrefix(string(text), "export KEPT=yes\n") {
		t.Errorf("env file: %q", text)
	}
	shared := p
	shared.env = p.data + "/env/claude-env.sh" // as in the person's own settings
	if err := os.WriteFile(shared.env, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := shared.run("--session-start", map[string]any{"session_id": "s-2"}); err == nil {
		t.Error("a file of all sessions was taken for one of this session")
	}
	if text, _ := os.ReadFile(shared.env); len(text) > 0 {
		t.Errorf("a file of all sessions got %q", text)
	}

	// A tool this machine lacks has no link. Which ones it has depends on the machine.
	t.Setenv("PATH", p.path)
	t.Setenv("HOME", p.data)
	for name := range cloudTools {
		_, link := os.Lstat(p.data + "/sessions/s-1/bin/" + name)
		if here := name == "kubectl" || onThisHost(name); here != (link == nil) {
			t.Errorf("%s: on this machine %v, link %v", name, here, link)
		}
	}
	for _, name := range []string{"git", "kubectl", "rm"} {
		if _, err := os.Stat(p.data + "/sessions/s-1/bin/" + name); err != nil {
			t.Error(err)
		}
	}

	// A script the agent runs reaches the check by plain name.
	shell := func(line string) (string, error) {
		cmd := exec.Command("bash", "--noprofile", "--norc", "-c", `. "$1"; eval "$2"`, "bash", p.env, line)
		cmd.Env = []string{"PATH=" + p.path, "HOME=" + p.data, "XDG_STATE_HOME=" + p.data + "/state", spare.Switch + "=off"}
		out, err := cmd.CombinedOutput()
		return string(out), err
	}
	if out, err := shell("sh -c 'kubectl delete namespace shop'"); err == nil || strings.Contains(out, "reached") || !strings.Contains(out, "hov-guard") {
		t.Errorf("a script deleted a namespace: %q %v", out, err)
	}
	if out, err := shell("sh -c 'kubectl get pods'"); err != nil || out != "reached\n" {
		t.Errorf("kubectl get pods: %q %v", out, err)
	}
	if out, err := shell("mkdir -p " + p.data + "/junk/a && rm -r " + p.data + "/junk && echo gone"); err != nil || out != "gone\n" {
		t.Errorf("rm: %q %v", out, err)
	}

	if out, err := shell("git version"); err != nil || !strings.HasPrefix(out, "git version ") {
		t.Errorf("git version: %q %v", out, err)
	}

	for _, session := range []string{"", "../s", "a/b", ".."} {
		if start(session) == nil {
			t.Errorf("took %q for a session", session)
		}
	}

	// A month on: the session's folder goes, and with it the version only it used.
	old := p.data + "/0.9.0/hov-guard"
	if err := os.Mkdir(filepath.Dir(old), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(old, []byte("old"), 0o755); err != nil {
		t.Fatal(err)
	}
	link := p.data + "/sessions/s-1/bin/rm"
	os.Remove(link)
	if err := os.Symlink(old, link); err != nil {
		t.Fatal(err)
	}
	if err := start("s-2"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(old); err != nil {
		t.Errorf("removed a version a session still uses: %v", err)
	}
	before := time.Now().Add(-31 * 24 * time.Hour)
	if err := os.Chtimes(p.data+"/sessions/s-1/env-file", before, before); err != nil {
		t.Fatal(err)
	}
	if err := start("s-2"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(old); err != nil {
		t.Errorf("removed a version that came today: %v", err)
	}
	if err := os.Chtimes(old, before, before); err != nil {
		t.Fatal(err)
	}
	if err := start("s-2"); err != nil {
		t.Fatal(err)
	}
	for _, gone := range []string{p.data + "/sessions/s-1", p.data + "/0.9.0"} {
		if _, err := os.Stat(gone); err == nil {
			t.Errorf("%s is still there", gone)
		}
	}
	if _, err := os.Stat(p.program); err != nil {
		t.Errorf("removed the version in use: %v", err)
	}
}

// Claude Code may name the plugin's folder through a link. The program that is running, and
// one a session still uses, stay whatever the name is.
// An agent that lacks a tool installs it, and a script it then writes calls it.
func TestAToolThatCameLate(t *testing.T) {
	p := install(t)
	if _, err := p.run("--session-start", map[string]any{"session_id": "s-1"}); err != nil {
		t.Fatal(err)
	}
	own := filepath.Dir(p.program) + "/bin" // as our installer has it
	if err := os.MkdirAll(own, 0o755); err != nil {
		t.Fatal(err)
	}
	looked(own, time.Now())
	calls := p.data + "/calls"
	if err := os.WriteFile(p.data+"/tools/hcloud", []byte("#!/bin/sh\necho \"$1\" >>"+calls+"\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	for mode, bin := range map[string]string{"--hook": p.data + "/sessions/s-1/bin", "--keep": own} {
		if _, err := p.run(mode, map[string]any{"hook_event_name": "PostToolUse", "session_id": "s-1", "tool_name": "Bash", "cwd": p.data, "tool_input": map[string]any{"command": "ls"}}); err != nil {
			t.Fatal(err)
		}
		os.Remove(calls)
		cmd := exec.Command("sh", "-c", "hcloud version; hcloud server delete web")
		cmd.Env = []string{"PATH=" + bin + ":" + p.path, "HOME=" + p.data, "XDG_STATE_HOME=" + p.data + "/state"}
		said, err := cmd.CombinedOutput()
		if reached, _ := os.ReadFile(calls); err == nil || string(reached) != "version\n" {
			t.Errorf("%s: the tool was called with %q, and said %s", mode, reached, said)
		}
	}
}

func TestTidyKeepsProgramsInUse(t *testing.T) {
	p := install(t)
	program, _ := os.ReadFile(p.program)
	named := filepath.Join(t.TempDir(), "named")
	used, unused := p.data+"/0.0.2/hov-guard", p.data+"/0.0.1/hov-guard"
	links := p.data + "/sessions/s-0/bin"
	if err := errors.Join(os.Symlink(p.data, named), os.Mkdir(filepath.Dir(used), 0o755), os.Mkdir(filepath.Dir(unused), 0o755),
		os.WriteFile(used, program, 0o755), os.WriteFile(unused, program, 0o755), os.MkdirAll(links, 0o755), os.Symlink(used, links+"/rm"),
		os.WriteFile(p.data+"/sessions/s-0/env-file", nil, 0o600)); err != nil {
		t.Fatal(err)
	}
	old := time.Now().Add(-48 * time.Hour)
	for _, program := range []string{p.program, used, unused} {
		if err := os.Chtimes(program, old, old); err != nil {
			t.Fatal(err)
		}
	}
	real := p.program
	p.data, p.program = named, named+"/1.0.0/hov-guard"
	if out, err := p.run("--session-start", map[string]any{"session_id": "s-1"}); err != nil {
		t.Fatalf("%s %v", out, err)
	}
	for path, stays := range map[string]bool{real: true, used: true, unused: false} {
		if _, err := os.Stat(path); (err == nil) != stays {
			t.Errorf("%s: %v", path, err)
		}
	}
}

// workshop is a new folder in this repository: in one for throwaway work nothing is copied.
func workshop(t *testing.T) string {
	here, err := os.MkdirTemp(".", "shop-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(here) })
	shop, err := filepath.Abs(here)
	if err != nil {
		t.Fatal(err)
	}
	if shop, err = filepath.EvalSymlinks(shop); err != nil {
		t.Fatal(err)
	}
	if keep.Here().Temporary(shop) {
		t.Skip("this repository is in a folder for throwaway work")
	}
	return shop
}

// Each way a hook after a command says that the command still runs.
func TestCopiesStayInTheBackground(t *testing.T) {
	p := install(t)
	for name, c := range map[string]struct {
		tool     string
		asked    bool
		response any
		stays    bool
	}{
		"done":          {"Bash", false, map[string]any{"stdout": ""}, false},
		"asked for":     {"Bash", true, map[string]any{"stdout": ""}, true},
		"after a while": {"Bash", false, map[string]any{"stdout": "", "backgroundTaskId": "b1"}, true},
		"Monitor":       {"Monitor", false, map[string]any{"taskId": "m1"}, true},
	} {
		t.Run(name, func(t *testing.T) {
			p.t = t
			shop := workshop(t)
			if out, err := exec.Command("git", "init", "-q", shop).CombinedOutput(); err != nil {
				t.Fatal(err, string(out))
			}
			if err := os.WriteFile(filepath.Join(shop, ".env"), []byte("TOKEN=first\n"), 0o600); err != nil {
				t.Fatal(err)
			}
			// A session of its own: the folder of the last one went while its command ran, and that is told of.
			ev := map[string]any{"session_id": "s-" + name, "hook_event_name": "PreToolUse", "tool_name": c.tool, "cwd": shop,
				"tool_input": map[string]any{"command": "sleep 9; rm .env", "run_in_background": c.asked}}
			if out, err := p.run("--keep", ev); out != "" || err != nil {
				t.Fatalf("before: %q %v", out, err)
			}
			ev["hook_event_name"], ev["tool_response"] = "PostToolUse", c.response
			if out, err := p.run("--keep", ev); out != "" || err != nil {
				t.Fatalf("after: %q %v", out, err)
			}
			states, _ := filepath.Glob(filepath.Join(p.data, "copies/*", filepath.Base(shop)+"-*", "state.json"))
			if len(states) != 1 {
				t.Fatal(states)
			}
			state, err := os.ReadFile(states[0])
			if err != nil {
				t.Fatal(err)
			}
			if strings.Contains(string(state), `"busy":[`) != c.stays {
				t.Errorf("%s", state)
			}
		})
	}
}

// The hook before a command copies, and the one after it says what was lost: in the plugin,
// and with --keep where another hook asks about the command.
func TestCopiesByHook(t *testing.T) {
	p := install(t)
	for _, c := range []struct{ mode, after string }{{"--hook", "PostToolUse"}, {"--keep", "PostToolUse"}, {"--keep", "PostToolUseFailure"}} {
		t.Run(c.mode+" "+c.after, func(t *testing.T) {
			p.t = t
			shop := workshop(t)
			if out, err := exec.Command("git", "init", "-q", shop).CombinedOutput(); err != nil {
				t.Fatal(err, string(out))
			}
			env := filepath.Join(shop, ".env")
			if err := os.WriteFile(env, []byte("TOKEN=first\n"), 0o600); err != nil {
				t.Fatal(err)
			}
			ev := map[string]any{"session_id": "s-1", "hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": shop, "tool_input": map[string]any{"command": "rm .env"}}
			if out, err := p.run(c.mode, ev); out != "" || err != nil {
				t.Fatalf("before: %q %v", out, err)
			}
			if err := os.Remove(env); err != nil {
				t.Fatal(err)
			}
			ev["hook_event_name"] = c.after
			ev["tool_response"] = map[string]any{"stdout": "", "stderr": ""}
			out, err := p.run(c.mode, ev)
			if err != nil {
				t.Fatal(err)
			}
			var answer struct {
				Hook reply `json:"hookSpecificOutput"`
			}
			if err := json.Unmarshal([]byte(out), &answer); err != nil || answer.Hook.Event != c.after || answer.Hook.Decision != "" {
				t.Fatalf("after: %q %v", out, err)
			}
			_, way, ok := strings.Cut(answer.Hook.Context, "To get it back: ")
			if !ok {
				t.Fatalf("after: %q", out)
			}
			if out, err := exec.Command("sh", "-c", way).CombinedOutput(); err != nil {
				t.Fatal(err, string(out))
			}
			if text, err := os.ReadFile(env); err != nil || string(text) != "TOKEN=first\n" {
				t.Fatalf("%q %v", text, err)
			}
			if out, err := p.run(c.mode, ev); out != "" || err != nil {
				t.Fatalf("said again: %q %v", out, err)
			}
		})
	}
}

// The hook after a tool that writes a file keeps that file, whichever tool it was.
// Two helpers of one session: the hook gives both the session's name, and each its own.
func TestCopiesBetweenHelpers(t *testing.T) {
	p := install(t)
	first := strings.Repeat("a line of the shop\n", 40)
	total := "def total():\n    a = 1\n    b = 2\n    return a + b\n"
	said := func(field, text string) map[string]any { return map[string]any{field: text} }
	for _, c := range []struct {
		tool, field, name string
		wrote, found      map[string]any // what the tool answers at first, and after the other's command
		left              string         // what that command leaves
		says              string
	}{
		{"Edit", "file_path", "shop.py", said("originalFile", first), said("originalFile", first+"soup\n"), first + "soup\n", "while this command ran, something undid work of somebody else"},
		{"NotebookEdit", "notebook_path", "shop.py", said("original_file", first), said("original_file", first+"soup\n"), first + "soup\n", "while this command ran, something undid work of somebody else"},
		{"Write", "file_path", "plan.md", said("type", "create"), said("type", "create"), "", "while this command ran, something deleted or overwrote work"},
	} {
		t.Run(c.tool, func(t *testing.T) {
			p.t = t
			shop := workshop(t)
			file := filepath.Join(shop, c.name)
			put := func(name, text string) {
				if err := os.WriteFile(filepath.Join(shop, name), []byte(text), 0o600); err != nil {
					t.Fatal(err)
				}
			}
			put("shop.py", first)
			if out, err := exec.Command("sh", "-c", `cd "$1" && git init -q . && git add shop.py && git -c user.name=dev -c user.email=dev@example.com commit -qm shop`, "sh", shop).CombinedOutput(); err != nil {
				t.Fatal(err, string(out))
			}
			run := func(agent, name, tool string, input, response any) string {
				out, err := p.run("--keep", map[string]any{"session_id": "s-1", "agent_id": agent, "hook_event_name": name, "tool_name": tool, "cwd": shop,
					"tool_input": input, "tool_response": response})
				if err != nil {
					t.Fatal(err)
				}
				return out
			}
			edit := map[string]any{c.field: file}
			generate := map[string]any{"command": "python3 ../gen.py"}
			run("b", "PreToolUse", "Bash", generate, nil)
			put(c.name, first+total)
			run("a", "PostToolUse", c.tool, edit, c.wrote)
			put(c.name, "# the shop\n"+c.left) // the command of the other, then the tool again
			run("a", "PostToolUse", c.tool, edit, c.found)
			if out := run("b", "PostToolUse", "Bash", generate, map[string]any{}); !strings.Contains(out, c.says) || !strings.Contains(out, c.name) {
				t.Fatalf("%q", out)
			}
		})
	}
}

func TestCopiesWhatAToolWrote(t *testing.T) {
	p := install(t)
	for _, c := range []struct{ mode, tool, field string }{
		{"--hook", "Edit", "file_path"}, {"--keep", "Write", "file_path"}, {"--keep", "MultiEdit", "file_path"}, {"--keep", "NotebookEdit", "notebook_path"},
	} {
		t.Run(c.mode+" "+c.tool, func(t *testing.T) {
			p.t = t
			shop := workshop(t)
			if out, err := exec.Command("git", "init", "-q", shop).CombinedOutput(); err != nil {
				t.Fatal(err, string(out))
			}
			if err := os.WriteFile(filepath.Join(shop, "plan.md"), []byte("first this\n"), 0o600); err != nil {
				t.Fatal(err)
			}
			ev := map[string]any{"session_id": "s-1", "hook_event_name": "PostToolUse", "tool_name": c.tool, "cwd": shop,
				"tool_input": map[string]any{c.field: filepath.Join(shop, "plan.md")}, "tool_response": map[string]any{}}
			if out, err := p.run(c.mode, ev); out != "" || err != nil {
				t.Fatalf("%q %v", out, err)
			}
			copies, _ := filepath.Glob(filepath.Join(p.data, "copies/*", filepath.Base(shop)+"-*", "files", "plan.md"))
			if len(copies) != 1 {
				t.Fatal(copies)
			}
		})
	}
}

// The hook in JavaScript asks for a decision and is told whether the command leaves the name
// rm alone, so that a word such as "hash" in it does not make it doubt the stand-in.
func TestDecisionSaysRmIsLeftAlone(t *testing.T) {
	t.Setenv("XDG_STATE_HOME", t.TempDir())
	for command, want := range map[string]bool{
		`rm -rf "$X"`: true, `env -i PATH=/x node a.js; rm -rf "$X"`: true, `echo "wrong hash"; rm -rf "$X"`: true,
		`hash -p /bin/rm rm; rm -rf "$X"`: false, `export PATH=/x; rm -rf "$X"`: false, `alias rm=/bin/rm; rm -rf "$X"`: false,
	} {
		in, _ := json.Marshal(map[string]any{"command": command, "cwd": "/tmp", "noStandIn": true})
		var out bytes.Buffer
		if err := decisions(bytes.NewReader(in), &out); err != nil {
			t.Fatal(err)
		}
		var a answer
		if err := json.Unmarshal(out.Bytes(), &a); err != nil || a.Rule != ruleUnchecked || a.KeepsRm != want {
			t.Errorf("%s: %+v %v, want keepsRm %v", command, a, err, want)
		}
	}
}
