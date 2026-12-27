package main

import (
	"bytes"
	"encoding/json"
	"os/exec"
	"strings"
	"testing"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/filepath"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

// The test program stands in for the installed one when Remove-Item asks it.
func TestMain(m *testing.M) {
	if len(os.Args) == 2 && os.Args[1] == "--decide" || strings.HasPrefix(filepath.Base(os.Args[0]), "terraform") {
		main()
		return
	}
	os.Exit(m.Run())
}

// What the hook gives back for a PowerShell command is run in PowerShell, on throwaway folders.
func TestRemoveItem(t *testing.T) {
	const say = "; Write-Output \"end $? $LASTEXITCODE\""
	for _, shell := range []string{"powershell", "pwsh"} {
		if _, err := exec.LookPath(shell); err != nil {
			t.Logf("no %s here", shell)
			continue
		}
		t.Run(shell, func(t *testing.T) {
			// For links to this very program, which some versions of Windows do not delete while it runs. It
			// is made before TEMP becomes a folder of the lab.
			data, err := os.MkdirTemp("", "hov-guard-test-")
			if err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { os.RemoveAll(data) })
			l := newLab(t)
			t.Setenv("HOME", l.home)
			t.Setenv("USERPROFILE", os.Native(l.home))
			t.Setenv("XDG_STATE_HOME", l.root+"/state")
			t.Setenv("HOV_GUARD_KEEP", "off")
			for _, name := range []string{"TEMP", "TMP"} {
				t.Setenv(name, os.Native(l.root+"/tmp"))
			}
			there := func(name string) bool { _, err := os.Lstat(filepath.Join(l.repo, name)); return err == nil }
			ask := func(command string) (given string) {
				event, err := json.Marshal(map[string]any{"hook_event_name": "PreToolUse", "session_id": "s", "tool_name": "PowerShell", "permission_mode": "bypassPermissions",
					"cwd": os.Native(l.repo), "tool_input": map[string]any{"command": command, "timeout": 5000}})
				if err != nil {
					t.Fatal(err)
				}
				var said bytes.Buffer
				if err := hook(bytes.NewReader(event), &said); err != nil {
					t.Fatalf("%s: %v", command, err)
				}
				var answer struct {
					Hook struct {
						Decision string `json:"permissionDecision"`
						Input    struct {
							Command string
							Timeout int
						} `json:"updatedInput"`
					} `json:"hookSpecificOutput"`
				}
				if said.Len() > 0 {
					if err := json.Unmarshal(said.Bytes(), &answer); err != nil || answer.Hook.Decision != "" || answer.Hook.Input.Timeout != 5000 {
						t.Fatalf("%s: %v %s", command, err, said.String())
					}
				}
				if answer.Hook.Input.Command != "" {
					return answer.Hook.Input.Command
				}
				return command
			}
			run := func(command string) (given, out string) {
				given = ask(command)
				cmd := exec.Command(shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", given)
				cmd.Dir = os.Native(l.repo)
				text, _ := cmd.CombinedOutput()
				return given, string(text)
			}

			for _, command := range []string{
				`$p = $HOME + "x"; Remove-Item -Recurse -Force ($p -replace "x$", "")`,
				`$p = (Get-Item $HOME).FullName; $p = $p.ToString(); rm -r -fo $p`,
				`$p = "{0}" -f $HOME; Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $p`,
				`$p = "{0}" -f $HOME; try { Remove-Item -Recurse -Force $p } catch { "caught" }`,
				`$p = "{0}\*" -f $HOME; Remove-Item -Recurse -Force $p`,
				`$p = "{0}\SITES\rep*" -f $HOME; Remove-Item -Recurse -Force $p`,
				`$env:HOV_GUARD_REMOVE = "$HOME\SITES\repo-b"; $p = "{0}" -f $PWD; Remove-Item -Recurse -Force $p`,
				`$env:HOV_GUARD_REMOVE = "*"; $p = "{0}" -f $PWD; Remove-Item -Recurse -Force $p`,
				`$env:HOV_GUARD_REMOVE = "repo-a"; cd ..; $p = "{0}\repo-a" -f $PWD; Remove-Item -Recurse -Force $p`,
				`$p = "\\?\{0}" -f $PWD; Remove-Item -Recurse -Force -LiteralPath $p`,
				`$p = "\\localhost\" + "$PWD".Replace(":", "$"); Remove-Item -Recurse -Force $p`,
				`cd ..; $p = "rep*{0}*" -f "\"; Remove-Item -Recurse -Force $p`,
				`cd ..; attrib +h repo-a; $p = "{0}*" -f "repo-"; Remove-Item -Recurse -Force $p`,
				`$p = "{0}*" -f ".g"; Remove-Item -Recurse -Force $p`,
				`$p = "{0}" -f "*"; Remove-Item -Recurse -Force $p`,
				`$p = "{0}*" -f "*"; Remove-Item -Recurse $p`,
				`$p = "{0}" -f "*"; $x = "{0}" -f ".git"; Remove-Item -Recurse -Force $p -Exclude $x`,
				`$p = "{0}" -f "*"; $x = "{0}.tmp" -f "*"; Remove-Item -Recurse $p -Filter $x`,
				`$p = "{0}" -f "*"; $x = "*.md", ("{0}" -f "*"); Remove-Item -Recurse -Force $p -Include $x`,
				`cd ..; attrib +h repo-a; $p = "{0}\*" -f "repo-a"; Remove-Item -Recurse $p`,
				`$p = "{0}\*" -f ".git"; Remove-Item -Recurse $p`,
				`$p = "{0}.vhdx" -f "disk"; Set-Content $p 1; Remove-Item $p; if (-not (Test-Path $p)) { Remove-Item README.md }`,
				`cd ..; git init -q "r[1]"; Set-Content -LiteralPath "r[1]\a" 1; $p = [WildcardPattern]::Escape("$PWD\r[1]"); Remove-Item -Recurse -Force $p; if (-not (Test-Path -LiteralPath "r[1]\a")) { Remove-Item repo-a\README.md }`,
				`Set-Content clean.ps1 'param($d) ri -r -fo $d'; .\clean.ps1 ("{0}" -f $PWD)`,
				`$n = "{0}" -f "SITES"; Get-ChildItem $HOME -Directory | Where-Object Name -eq $n | Remove-Item -Recurse -Force`,
				`function Clean($d) { Remove-Item -LiteralPath $d -Recurse -Force }; Clean ("{0}" -f $PWD)`,
			} {
				given, out := run(command + say)
				if given == command+say || !strings.Contains(out, "hov-guard refused") || !there("README.md") || !there("../../notes.txt") {
					t.Fatalf("%s: not refused, or something is gone\n%s", command, out)
				}
			}
			// A script that calls a cloud tool finds the stand-in first.
			t.Setenv("CLAUDE_PLUGIN_DATA", data)
			self, err := os.Executable()
			if err != nil {
				t.Fatal(err)
			}
			if err := os.MkdirAll(data+"/sessions/s/bin", 0o755); err != nil {
				t.Fatal(err)
			}
			if err := link(self, data+"/sessions/s/bin/terraform.exe"); err != nil {
				t.Fatal(err)
			}
			// The real one is a script for Git Bash, as npm installs them, and PowerShell has no sed.
			if err := os.MkdirAll(l.root+"/real", 0o755); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(l.root+"/real/terraform", []byte("#!/bin/sh\n[ \"$1\" = show ] && exec cmd.exe //c echo native \"$@\"\necho \"real $*\" | sed s/real/really/\n"), 0o755); err != nil {
				t.Fatal(err)
			}
			path := os.Native(l.root + "/real")
			for _, entry := range strings.Split(os.Getenv("PATH"), ";") {
				if lower := strings.ToLower(entry); !strings.Contains(lower, `\usr\bin`) && !strings.Contains(lower, `\mingw`) {
					path += ";" + entry
				}
			}
			t.Setenv("PATH", path)
			for file, text := range map[string]string{"plan.ps1": "terraform plan 'a b' 'x&y'\n", "show.ps1": "terraform show /v9/a --path=/b '/c;/d' //e /subscriptions/a:/b\n", "install.ps1": "terraform version; [Environment]::SetEnvironmentVariable('Path', $env:Path, 'User')\n", "deploy.ps1": "terraform destroy -auto-approve\n", "package.json": `{"scripts": {"down": "terraform destroy -auto-approve"}}`} {
				if err := os.WriteFile(l.repo+"/"+file, []byte(text), 0o644); err != nil {
					t.Fatal(err)
				}
			}
			for _, command := range []string{`.\deploy.ps1`, `cd ..; .\repo-a\deploy.ps1`} {
				if _, out := run(command); !strings.Contains(out, "deletes every resource") {
					t.Errorf("%s: terraform was not stopped\n%s", command, out)
				}
			}
			if _, out := run(`.\plan.ps1`); !strings.Contains(out, "really plan a b x&y") {
				t.Errorf("terraform plan did not reach the real one\n%s", out)
			}
			if _, out := run(`.\show.ps1`); !strings.Contains(out, `native show /v9/a --path=/b /c;/d //e /subscriptions/a:/b`) {
				t.Errorf("a program of Windows got other words\n%s", out)
			}
			if given := ask(`npm run down`); !strings.Contains(given, "sessions") {
				t.Errorf("npm run: %s", given)
			}
			for _, command := range []string{`.\install.ps1`, `rm x.txt; setx PATH "$env:PATH;C:\tool"`} { // which would keep the folder for good
				if given := ask(command); strings.Contains(given, "sessions") {
					t.Errorf("%s: %s", command, given)
				}
			}

			for _, one := range []struct{ command, ends string }{
				{`mkdir dist/a, build | Out-Null; Remove-Item -Recurse dist, build; Test-Path dist, build`, "False False"},
				{`mkdir dist/a, build | Out-Null; "dist", "build" | Remove-Item -Recurse; Test-Path dist, build`, "False False"},
				{`mkdir b1, b2 | Out-Null; Remove-Item b* -Recurse; Test-Path b1, b2`, "False False"},
				{`mkdir star/a | Out-Null; Remove-Item star\* -Recurse; Test-Path star, star/a`, "True False"},
				{`mkdir "it's [1]" | Out-Null; Remove-Item -LiteralPath "it's [1]" -Recurse; Test-Path -LiteralPath "it's [1]"`, "False"},
				{`mkdir wi | Out-Null; Remove-Item wi -Recurse -WhatIf 6>$null | Out-Null; Remove-Item wi -Recurse; Test-Path wi`, "False"},
				{`Set-Content one.txt 1; Remove-Item one.txt; Test-Path one.txt`, "False"},
				{`cmd /c exit 7; mkdir seven | Out-Null; Remove-Item seven -Recurse; $LASTEXITCODE`, "7"},
				{`Remove-Item nothere -Recurse -ErrorAction SilentlyContinue; "went on"`, "went on"},
				{`try { Remove-Item nothere -ErrorAction Stop } catch { $_.CategoryInfo.Category.ToString() }`, "ObjectNotFound"},
				{`$env:HG_X = "1"; Remove-Item Env:HG_X; Test-Path Env:HG_X`, "False"},
				{`[Console]::InputEncoding = [Text.Encoding]::UTF8; mkdir bom | Out-Null; Remove-Item bom -Recurse; Test-Path bom`, "False"},
				{`mkdir logs/a, logs/b.log | Out-Null; Set-Content logs/c.log 1; $p = "{0}\*" -f "logs"; Remove-Item $p -Recurse -Include *.log; (Get-ChildItem logs).Name`, "a"},
				{`$name = 1; $folder = 1; $drive = 1; Remove-Item Variable:name, Variable:folder, Variable:drive; "[$name$folder$drive]"`, "[]"},
				{`$x = 1; Remove-Item Variable:x; Test-Path Variable:x`, "False"},
				{`function gone { }; Remove-Item Function:gone; Test-Path Function:gone`, "False"},
				{`Set-StrictMode -Version Latest; $ErrorActionPreference = "Stop"; mkdir dist | Out-Null; Remove-Item -Recurse -Force dist; Test-Path dist`, "False"},
				{`1..40 | ForEach-Object { mkdir "many/$_" } | Out-Null; Get-ChildItem many | Remove-Item -Recurse -Force; (Get-ChildItem many).Count; Remove-Item many`, "0"},
				{`$p = "{0}\SITES\repo-b" -f $HOME; git init -q $p; Set-Content $p\a 1; $env:HOV_GUARD_REMOVE = "$HOME\SITES\repo-b"; Remove-Item -Recurse -Force $p; Test-Path $p`, "False"},
				{`$p = "{0}\SITES\repo-c" -f $HOME; git init -q $p; $env:HOV_GUARD_REMOVE = "/" + $HOME.Substring(0, 1).ToLower() + $HOME.Substring(2).Replace("\", "/") + "/SITES/repo-c"; Remove-Item -Recurse -Force $p; Test-Path $p`, "False"},
			} {
				given, out := run(one.command)
				if given == one.command || !strings.HasSuffix(strings.Join(strings.Fields(out), " "), one.ends) || strings.Contains(out, "Error") {
					t.Errorf("%s: want %s\n%s", one.command, one.ends, out)
				}
			}
			for _, command := range []string{`Get-ChildItem .`, `git status --short`, `npm run build`, "param($a)\nRemove-Item $a", `using namespace System.IO; rm x.txt`} {
				if in := (event{Tool: powerShell, Mode: "bypassPermissions", raw: []byte(`{"tool_input":{}}`)}).with(command); in != nil {
					t.Errorf("%s: put in front of a command that does not need it, or cannot have it", command)
				}
			}
			if in := (event{Tool: powerShell, Mode: "default", raw: []byte(`{"tool_input":{}}`)}).with(`Remove-Item x`); in != nil {
				t.Error("put in where Claude Code asks")
			}
		})
	}
}

func (ev event) with(command string) map[string]any {
	ev.Input.Command = command
	return ev.withStandIns(false, false)
}
