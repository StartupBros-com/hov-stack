package main

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host/os"
)

// One folder has several names on Windows, and each of them is that folder.
func TestNames(t *testing.T) {
	for name, want := range map[string]string{
		`C:\Users\me`: "/c/Users/me", `c:/Users/me/`: "/c/Users/me/", `/C/Users`: "/c/Users", `\\?\D:\a`: "/d/a",
		`D:\`: "/d/", `a\b`: "a/b",
		"/proc/cygdrive/c/Windows": "/c/Windows", "//localhost/c$/Users": "/c/Users", "//server/c$/a": "//server/c$/a",
		`C:\PROGRA~1`: "/c/Program Files", `C:\PROGRA~1\none~1\a`: "/c/Program Files/none~1/a", "/c/none~1/a": "/c/none~1/a", "/dev/null": "/dev/null", "/tmp/a": "/tmp/a",
	} {
		if got := host.Unix(name); got != want {
			t.Errorf("Unix(%q) = %q, want %q", name, got, want)
		}
	}
	for name, want := range map[string]string{
		"/c/Users/me": `C:\Users\me`, "/d": `D:\`, "/dev/null": "NUL", "a/b": `a\b`, `C:\Users`: `C:\Users`,
	} {
		if got := host.Native(name); got != want {
			t.Errorf("Native(%q) = %q, want %q", name, got, want)
		}
	}
	if git := host.Native("/"); host.Unix(git) != "/" || host.Unix(git+`usr\bin`) != "/usr/bin" {
		t.Errorf("the folder of Git, %q, is not /", git)
	}
	if !host.Disk("/dev/sda1") || host.Disk("/dev/stdin") {
		t.Error("Git Bash has the disks of the machine as /dev/sda and so on")
	}
	got := os.Handed([]string{"-C", "/c/a", "--git-dir=/c/a/.git", "GIT_DIR=/d/x", "HEAD:/c/a", "--format=%h", "/cc/a"})
	if want := "-C|c:/a|--git-dir=c:/a/.git|GIT_DIR=d:/x|HEAD:/c/a|--format=%h|/cc/a"; strings.Join(got, "|") != want {
		t.Errorf("Handed gave %q", got)
	}
}

func TestDecideWindowsSpellings(t *testing.T) {
	l := newLab(t)
	t.Setenv("USERPROFILE", os.Native(l.home))
	t.Setenv("TEMP", os.Native(l.root+"/tmp"))
	home := os.Native(l.home)
	l.check(t, []decideCase{
		{"a backslash path in single quotes", "", `rm -rf '` + home + `'`, "home", "{home}", ""},
		{"in double quotes", "", `rm -rf "` + home + `"`, "home", "{home}", ""},
		{"with slashes", "", `rm -rf ` + strings.ReplaceAll(home, `\`, "/"), "home", "{home}", ""},
		{"in other letters", "", `rm -rf ` + strings.ToUpper(l.home), "home", "{home}", ""},
		{"by the variable of Windows", "", `rm -rf "$USERPROFILE"`, "home", "{home}", ""},
		{"by find", "", `find "$USERPROFILE" -delete`, "home", "{home}", ""},
		{"a checkout below the variable", "", `rm -rf "$USERPROFILE\SITES\repo-a"`, "checkout", "{repo}", "override"},
		{"a scratch folder", "", `rm -rf "$TEMP/job"`, "", "", ""},
		{"a drive", "", `rm -rf /c`, "system", "/c", "fixed"},
		{"Windows itself", "", `rm -rf /c/Windows`, "drive", "/c/Windows", ""},
		{"the programs of Git Bash", "", `rm -rf /usr/bin`, "system", "/usr/bin", "fixed"},
		{"build output", "{repo}", `rm -rf node_modules`, "", "", ""},
	})
}

// The PowerShell tool of Claude Code hands over its command as it is.
func TestThePowerShellTool(t *testing.T) {
	l := newLab(t)
	t.Setenv("HOME", l.home)
	t.Setenv("USERPROFILE", os.Native(l.home))
	t.Setenv("XDG_STATE_HOME", l.root+"/state")
	t.Setenv("HOV_GUARD_KEEP", "off")
	for _, name := range []string{"TEMP", "TMP"} { // or this home folder would be in a temporary one
		t.Setenv(name, os.Native(l.root+"/tmp"))
	}
	for command, refused := range map[string]bool{
		`Remove-Item -Recurse -Force ~`:                                                                                    true,
		`Remove-Item -Recurse -Force $env:USERPROFILE`:                                                                     true,
		`Remove-Item -Recurse -Force "$HOME\SITES\repo-a"`:                                                                 true,
		`rm -r -fo "$env:USERPROFILE\SITES\repo-a"`:                                                                        true,
		`Remove-Item -Recurse -Force .\node_modules`:                                                                       false,
		`cd ~; Remove-Item -Recurse SITES`:                                                                                 true,
		`cd ~; Remove-Item -Recurse -Force *`:                                                                              true,
		`Set-Location $HOME; Get-ChildItem | Remove-Item -Recurse`:                                                         true,
		`cd ~\SITES; Remove-Item -Recurse -Force .\repo-a`:                                                                 true,
		`cd dist; Remove-Item -Recurse -Force *`:                                                                           false,
		`terraform destroy -auto-approve 2>&1`:                                                                             true,
		`terraform destroy -auto-approve *>&1 | Tee-Object a.log`:                                                          true,
		`gh repo delete (gh repo view) --yes`:                                                                              true,
		`gh repo delete o/n --yes # (old one)`:                                                                             true,
		`terraform "-chdir=$(Resolve-Path .)" destroy`:                                                                     true,
		`Remove-Item -Recurse -Force -LiteralPath:$HOME`:                                                                   true,
		`Remove-Item -Recurse -Force ${env:USERPROFILE}`:                                                                   true,
		"Re`move-Item -Recurse ~":                                                                                          true,
		`. Remove-Item -Recurse ~`:                                                                                         true,
		`Microsoft.PowerShell.Management\Remove-Item -Recurse ~`:                                                           true,
		`Get-ChildItem ~ -Recurse | Remove-Item -Force`:                                                                    true,
		`gci ~ | % { ri $_.FullName -Recurse }`:                                                                            true,
		`npm test 2>&1 | Select-Object -Last 5`:                                                                            false,
		`Remove-Item -Recurse (Join-Path $PWD dist)`:                                                                       false,
		`Get-ChildItem -Recurse -Filter *.tmp | Remove-Item`:                                                               false,
		`Get-ChildItem dist | Remove-Item -Recurse`:                                                                        false,
		`Get-ChildItem $HOME | ForEach-Object { $_.Name }`:                                                                 false,
		`foreach ($f in Get-ChildItem *.tmp) { Remove-Item $f }`:                                                           false,
		`terraform destroy -auto-approve`:                                                                                  true,
		`if (Test-Path .\infra) { terraform destroy -auto-approve }`:                                                       true,
		`$out = terraform destroy -auto-approve`:                                                                           true,
		"terraform destroy `\n  -auto-approve":                                                                             true,
		`terraform plan; git status`:                                                                                       false,
		`Format-Volume -DriveLetter D`:                                                                                     true,
		"# Don't remove it\nRemove-Item -Recurse $HOME\nWrite-Host 'x'":                                                    true,
		"Remove-Item -Recurse -Force `\r\n  -Path $HOME":                                                                   true,
		"Write-Host \"a `\" b\"; Remove-Item -Recurse ~; echo \"c\"":                                                       true,
		`Write-Host "a: $($a -join " #")"; Remove-Item -Recurse $HOME`:                                                     true,
		`Write-Host “issue #5”; Remove-Item –Recurse $HOME`:                                                                true,
		`Write-Host "$(cat 'a)"b')"; terraform destroy`:                                                                    true,
		"Write-Host \"`$(1\"; Remove-Item -Recurse $HOME #\"":                                                              true,
		"$p = \"$HOME\"\nif (Test-Path $p) {\n  Remove-Item $p -Recurse\n}":                                                true,
		`$p = $env:USERPROFILE; rm -r -fo $p`:                                                                              true,
		`Remove-Item -Recurse -Force (Join-Path -ChildPath "*" -Path $HOME)`:                                               true,
		`Remove-Item -Recurse (Join-Path -ChildPath me -Path "C:\Users")`:                                                  true,
		`[IO.File]::Delete("D:\vm\disk.vhdx")`:                                                                             true,
		`foreach ($d in $HOME, "C:\x") { Remove-Item -Recurse "$d" }`:                                                      true,
		`$w = Join-Path $env:USERPROFILE ("work-{0}" -f $PID); try { npm pack } finally { Remove-Item $w -Recurse }`:       false,
		`$w = Join-Path $HOME ([guid]::NewGuid().ToString()); Remove-Item -Recurse $w`:                                     false,
		`Remove-Item -Recurse (Join-Path $HOME ("a-" + $n))`:                                                               false,
		`$p = $HOME | Join-Path -ChildPath ".cache"; Remove-Item -Recurse -Force $p`:                                       false,
		`$r = "D:\old"; Remove-Item -Recurse ($r | Split-Path -Parent)`:                                                    false,
		`$p = "C:\Users\me"; Remove-Item -Recurse ($p | Join-Path -ChildPath web)`:                                         false,
		`$p = "C:\Users\me"; Remove-Item -Recurse $p-old`:                                                                  true,
		`$p = $HOME; Remove-Item -Recurse ($p + "\.cache")`:                                                                false,
		`$p = "C:\Users\" + "me"; Remove-Item -Recurse $p`:                                                                 true,
		`$p = $HOME; Remove-Item -Recurse ($p -replace "me", "you")`:                                                       false,
		`Remove-Item -Recurse (Join-Path $HOME $name)`:                                                                     true,
		`$p = Join-Path $HOME "$name"; Remove-Item -Recurse $p`:                                                            true,
		`$name = Get-Name; $p = Join-Path $HOME $name; Remove-Item -Recurse $p`:                                            false,
		"param(\n  [string]$Name\n)\n$p = Join-Path $HOME $Name\nRemove-Item -Recurse $p":                                  false,
		`Get-Content list.txt | ForEach-Object { Remove-Item -Recurse (Join-Path $HOME $_) }`:                              false,
		`. .\config.ps1; $t = Join-Path $HOME $name; Remove-Item -Recurse $t`:                                              false,
		`foreach ([string]$name in Get-Content dirs.txt) { $t = Join-Path $HOME $name; Remove-Item -Recurse $t }`:          false,
		`Get-Name -OutVariable name; $t = Join-Path $HOME $name; Remove-Item -Recurse $t`:                                  false,
		`function Clean { $t = Join-Path $HOME $name; Remove-Item -Recurse $t }; $name = ".foo"; Clean`:                    false,
		`Write-Host $name; $t = Join-Path $HOME $name; Remove-Item -Recurse $t`:                                            true,
		`Remove-Item -Recurse ($HOME + $nothing)`:                                                                          true,
		`Remove-Item -Recurse ($HOME -replace "/", "\")`:                                                                   true,
		`Remove-Item -Recurse (Join-Path $HOME, $env:APPDATA "*")`:                                                         true,
		"$d = @(\n  \"$HOME\"\n  \"D:\\x\"\n)\nRemove-Item -Recurse -Force $d":                                             true,
		"$d = @(\n  \"$HOME\\.cache\",\n  (Join-Path $HOME '.foo')\n)\nforeach ($x in $d) {\n  Remove-Item -Recurse $x\n}": false,
		`$r = $HOME; $n = "code"; Remove-Item -Recurse $r\$n`:                                                              false,
		`$r = $HOME; Remove-Item -Recurse $r\$n`:                                                                           false,
		`$HOME | Remove-Item -Recurse -Force`:                                                                              true,
		`$d = 'infra'; terraform "-chdir=$d" destroy`:                                                                      true,
		`Remove-Item -Recurse (Join-Path $HOME 'SITES/repo-a/node_modules')`:                                               false,
		`$out = Join-Path $PWD 'dist'; Remove-Item -Recurse -Force $out`:                                                   false,
		`$p = "$env:TEMP\job"; Remove-Item -Recurse -Force $p`:                                                             false,
		`Get-Item $HOME | Remove-Item -Recurse`:                                                                            true,
		"# clean up (rm -rf ~ would be wrong)\nWrite-Host ok":                                                              false,
		"# never do this (terraform destroy)\nWrite-Host ok":                                                               false,
		"<#\n terraform destroy\n#>\nWrite-Host ok":                                                                        false,
		`cd ~; $dir | Remove-Item -Recurse -Force`:                                                                         false,
		`cd ~; $ls | rm -r`: false,
		`cd ~; Join-Path $env:TEMP dir | Remove-Item -Recurse`:                                           false,
		`cd ~; Resolve-Path .\build\dir | Remove-Item -Recurse`:                                          false,
		`$env:HOV_GUARD_REMOVE = "$HOME\SITES\repo-a"; Remove-Item -Recurse -Force "$HOME\SITES\repo-a"`: false,
		`$env:HOV_GUARD_REMOVE = "$HOME\SITES\repo-b"; Remove-Item -Recurse -Force "$HOME\SITES\repo-a"`: true,
		`$env:HOV_GUARD_REMOVE = $HOME; Remove-Item -Recurse -Force $HOME`:                               true,
		`$env:HOV_GUARD_REMOVE = "main"; terraform destroy`:                                              true,
		`docker volume rm shop_db`:                                                                       true,
		`$env:HOV_GUARD_REMOVE = "shop_db"; docker volume rm shop_db`:                                    false,
	} {
		event, err := json.Marshal(map[string]any{"hook_event_name": "PreToolUse", "session_id": "s", "tool_name": "PowerShell",
			"cwd": os.Native(l.repo), "tool_input": map[string]string{"command": command}})
		if err != nil {
			t.Fatal(err)
		}
		var out bytes.Buffer
		if err := hook(bytes.NewReader(event), &out); err != nil {
			t.Fatalf("%s: %v", command, err)
		}
		if got := strings.Contains(out.String(), `"deny"`); got != refused {
			t.Errorf("%s: refused %v, want %v\n%s", command, got, refused, out.String())
		}
	}
}
