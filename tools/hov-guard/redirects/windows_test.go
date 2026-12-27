package main

import (
	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/host"
	"slices"
	"testing"

	"github.com/StartupBros-com/hov-stack/tools/hov-guard/redirects/keep"
)

// What a Windows shell is handed reaches the disks Windows holds, and the one file this
// WSL system lives in.
func TestDecideWindows(t *testing.T) {
	newLab(t).check(t, []decideCase{
		{"a disk", "", `powershell.exe -NoProfile -Command "Clear-Disk -Number 1 -RemoveData"`, ruleWindows, "", "fixed"},
		{"a volume, no -Command", "", `powershell.exe -NoProfile Format-Volume -DriveLetter E`, ruleWindows, "", "fixed"},
		{"a volume from a pipe", "", `powershell.exe -c 'Get-Volume -DriveLetter E | Format-Volume -FileSystem NTFS'`, ruleWindows, "", "fixed"},
		{"a partition", "", `pwsh.exe -ExecutionPolicy Bypass -Command 'Remove-Partition -DiskNumber 1 -PartitionNumber 2'`, ruleWindows, "", "fixed"},
		{"a new table", "", `powershell.exe 'Initialize-Disk -Number 2'`, ruleWindows, "", "fixed"},
		{"a disk, raised", "", `powershell.exe -c "Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile -Command \"Clear-Disk -Number 1\"'"`, ruleWindows, "", "fixed"},
		{"format", "", `cmd.exe /c format E: /q /y`, ruleWindows, "", "fixed"},
		{"diskpart, on a script", "", `diskpart.exe /s wipe.txt`, ruleWindows, "", "fixed"},
		{"diskpart, by its path", "", `/mnt/c/Windows/System32/diskpart.exe /s wipe.txt`, ruleWindows, "", "fixed"},
		{"diskpart, in a shell", "", `cmd.exe /c "echo clean | diskpart"`, ruleWindows, "", "fixed"},
		{"the shadow copies", "", `cmd.exe /c vssadmin delete shadows /all /quiet`, ruleWindows, "", "fixed"},
		{"the shadow copies, by wmic", "", `wmic.exe shadowcopy delete`, ruleWindows, "", "fixed"},
		{"one shadow copy, by wmic in a shell", "", `powershell.exe -c 'wmic shadowcopy where "ID=1" delete'`, ruleWindows, "", "fixed"},
		{"a disk, not tried out", "", `powershell.exe -c 'Clear-Disk -Number 1 -WhatIf:$false'`, ruleWindows, "", "fixed"},
		{"a disk, tried out by name", "", `powershell.exe -c 'Clear-Disk -Number 1 -WhatIf:$true'`, "", "", ""},
		{"a profile, options together", "", `cmd.exe /c 'rd /q/s C:\Users\me'`, ruleWindows, "", "fixed"},
		{"a profile, options against the name", "", `cmd.exe /c 'rd/s/q C:\Users\me'`, ruleWindows, "", "fixed"},
		{"a list, options together", "", `cmd.exe /c 'dir /s/b C:\Users\me'; wmic.exe shadowcopy list brief`, "", "", ""},
		{"the backups", "", `wbadmin.exe delete catalog -quiet`, ruleWindows, "", "fixed"},
		{"a profile", "", `powershell.exe -Command 'Remove-Item -Recurse -Force C:\Users\me'`, ruleWindows, "", "fixed"},
		{"a profile, quoted twice", "", `powershell.exe -Command "Remove-Item -Path \"C:\\Users\\me\\\" -Recurse"`, ruleWindows, "", "fixed"},
		{"a profile, its contents", "", `powershell.exe -c 'rm -r -fo C:/Users/me/*'`, ruleWindows, "", "fixed"},
		{"a profile, by its variable", "", `powershell.exe -c 'cd C:\; ri $env:USERPROFILE -Recurse'`, ruleWindows, "", "fixed"},
		{"a profile, by cmd", "", `cmd.exe /c 'rd /s /q %USERPROFILE%'`, ruleWindows, "", "fixed"},
		{"a drive", "", `cmd.exe /c del /s /q 'D:\*'`, ruleWindows, "", "fixed"},
		{"Windows itself", "", `cmd.exe /c 'rmdir /S /Q C:\Windows'`, ruleWindows, "", "fixed"},
		{"a profile, by .NET", "", `powershell.exe -c "[System.IO.Directory]::Delete('C:\Users\me', \$true)"`, ruleWindows, "", "fixed"},
		{"this home, from outside", "", `powershell.exe -c 'Remove-Item -Recurse \\wsl.localhost\Ubuntu\home\me'`, ruleWindows, "", "fixed"},
		{"the disk of this system", "", `powershell.exe -c 'Remove-Item C:\Users\me\AppData\Local\wsl\{ab12}\ext4.vhdx'`, ruleWindows, "", "fixed"},

		{"a profile, after a switch's colon", "", `powershell.exe -c 'Remove-Item -Recurse -LiteralPath:C:\Users\me'`, ruleWindows, "", "fixed"},
		{"a profile, by its long prefix", "", `powershell.exe -c 'Remove-Item -Recurse \\?\C:\Users\me'`, ruleWindows, "", "fixed"},
		{"a profile, through its share", "", `powershell.exe -c 'Remove-Item -Recurse "\\localhost\c$\Users\me"'`, ruleWindows, "", "fixed"},
		{"a profile, with a dot Windows drops", "", `powershell.exe -c 'Remove-Item -Recurse C:\Users\me.'`, ruleWindows, "", "fixed"},
		{"a disk, by its module", "", `powershell.exe -c 'Storage\Clear-Disk -Number 1'`, ruleWindows, "", "fixed"},
		{"a profile, listed into it", "", `powershell.exe -c 'Get-ChildItem C:\Users\me -Force | Remove-Item -Recurse -Force'`, ruleWindows, "", "fixed"},
		{"a physical disk", "", `powershell.exe -c 'Reset-PhysicalDisk -FriendlyName x'`, ruleWindows, "", "fixed"},
		{"a disk, in capitals", "", `PowerShell.exe -c 'Clear-Disk -Number 1'`, ruleWindows, "", "fixed"},
		{"a profile, in capitals", "", `CMD.EXE /c 'rd /s /q C:\Users\me'`, ruleWindows, "", "fixed"},
		{"diskpart, in capitals", "", `Diskpart.exe /s wipe.txt`, ruleWindows, "", "fixed"},
		{"a profile, in a block", "", `powershell.exe -c '& {Remove-Item C:\Users\me -Recurse}'`, ruleWindows, "", "fixed"},
		{"a profile, a switch with a value", "", `powershell.exe -c 'Remove-Item -Recurse:$true C:\Users\me'`, ruleWindows, "", "fixed"},
		{"a disk, the answer kept", "", `powershell.exe -c '$null = Clear-Disk -Number 1'`, ruleWindows, "", "fixed"},
		{"format, options first", "", `cmd.exe /c 'format /q E:'`, ruleWindows, "", "fixed"},
		{"a disk, second for another shell", "", `powershell.exe -c "Start-Process pwsh -ArgumentList '-NoProfile -Command \"cd x; Clear-Disk -Number 1\"'"`, ruleWindows, "", "fixed"},
		{"a profile, after a comment with an apostrophe", "", "powershell.exe -c \"# Don't keep it\nRemove-Item -Recurse C:/Users/me\nWrite-Host 'done'\"", ruleWindows, "", "fixed"},
		{"a profile, after such a text", "", "pwsh.exe -c \"@'\nDon't\n'@ | Out-File a; Remove-Item -Recurse C:/Users/me; echo 'x'\"", ruleWindows, "", "fixed"},
		{"a profile, on the next line", "", "powershell.exe -c 'Remove-Item -Recurse `\n  C:\\Users\\me'", ruleWindows, "", "fixed"},
		{"a profile, listed on one line and deleted on the next", "", "powershell.exe -c 'gci C:\\Users\\me `\r\n | ri -Recurse'", ruleWindows, "", "fixed"},
		{"a profile, handed on", "", `powershell.exe -c 'Get-Item C:\Users\me | Remove-Item -Recurse'`, ruleWindows, "", "fixed"},
		{"a profile, cmd has no such comments", "", `cmd.exe /c 'echo # & rd /s /q C:\Users\me'`, ruleWindows, "", "fixed"},
		{"a profile, in a comment", "", "powershell.exe -c '# not (rm -r C:\\Users\\me)\n<# Clear-Disk\nor diskpart #> echo ok'", "", "", ""},
		{"looking for the words", "", `powershell.exe -c "Select-String -Path x.log -Pattern 'error|diskpart'"`, "", "", ""},
		{"looking for the words in a pipe", "", `powershell.exe -c "Get-Content x.log | Select-String 'timeout|Clear-Disk'"`, "", "", ""},
		{"a word kept", "", `powershell.exe -c '$name = "Clear-Disk"; Get-Command $name'`, "", "", ""},
		{"a filtered list", "", `powershell.exe -c 'Get-ChildItem C:\Users\me -Filter *.tmp | Remove-Item -Recurse'`, "", "", ""},
		{"a list narrowed on the way", "", `powershell.exe -c 'gci C:\Users\me | ? Name -like "tmp*" | ri -Recurse'`, "", "", ""},
		{"a build folder", "", `powershell.exe -Command 'Remove-Item -Recurse -Force C:\Users\me\code\app\dist'`, "", "", ""},
		{"a temporary folder", "", `cmd.exe /c 'rd /s /q %TEMP%\build'`, "", "", ""},
		{"a profile, not recursive", "", `powershell.exe -c 'Remove-Item C:\Users\me\a.txt; Get-ChildItem C:\Users\me -Recurse'`, "", "", ""},
		{"tried out", "", `powershell.exe -c 'Remove-Item -Recurse C:\Users\me -WhatIf'`, "", "", ""},
		{"its help", "", `powershell.exe -c 'Get-Help Clear-Disk; Get-Command Format-Volume'`, "", "", ""},
		{"formatting text", "", `powershell.exe -c 'Get-Process | Format-Table; "{0}" -f 1'`, "", "", ""},
		{"copying a disk image", "", `powershell.exe -c 'Copy-Item ext4.vhdx E:\backup\'`, "", "", ""},
		{"a script", "", `powershell.exe -File 'C:\Users\me\clean.ps1'`, "", "", ""},
		{"looking at the shadow copies", "", `vssadmin.exe list shadows`, "", "", ""},
	})
}

// A folder a Windows shell removes is judged where this system sees it, by the rule for rm.
func TestDecideWindowsDrives(t *testing.T) {
	l := newLab(t)
	for _, c := range []struct {
		cwd, command string
		judged       []string
	}{
		{"", `powershell.exe -c 'Remove-Item -Recurse -Force Q:\Old\Documents'`, []string{host.Drives + "q/Old/Documents"}},
		{"", `cmd.exe /c 'rd /s /q "Q:\Users\me\Documents"'`, []string{host.Drives + "q/Users/me/Documents"}},
		{"", `powershell.exe -c 'gci Q:\Old\Documents | ri -Recurse'`, []string{host.Drives + "q/Old/Documents"}},
		{"", `powershell.exe -c 'Remove-Item -Recurse Q:\Old\*'`, []string{host.Drives + "q/Old"}},
		{host.Drives + "q/Old", `powershell.exe -c 'Remove-Item -Recurse Documents'`, []string{host.Drives + "q/Old/Documents"}},
		{"/home/me", `powershell.exe -c 'Remove-Item -Recurse Documents'`, nil},
		{"", `powershell.exe -c 'cd Q:\Users\me; Remove-Item -Recurse Documents'`, []string{host.Drives + "q/Users/me/Documents"}},
		{"", `powershell.exe -c 'Set-Location -Path "Q:\Users\me"; if ($x) { cd Pictures }; ri -r Old'`, []string{host.Drives + "q/Users/me/Pictures/Old"}},
		{"", `cmd.exe /c 'cd /d Q:\ && rd /s /q Users'`, []string{host.Drives + "q/Users"}},
		{host.Drives + "q/dev/app", `powershell.exe -c 'cd ..; Remove-Item -Recurse app'`, []string{host.Drives + "q/dev/app"}},
		{host.Drives + "q/dev/app", `cmd.exe /c 'cd \Users\me & rd /s /q Documents'`, []string{host.Drives + "q/Users/me/Documents"}},
		{host.Drives + "q/dev/app", `powershell.exe -c 'Push-Location web; npm ci; Pop-Location; Remove-Item -Recurse dist'`, []string{host.Drives + "q/dev/app/dist"}},
		{host.Drives + "q/dev/app", `powershell.exe -c 'cmd /c "cd .. && dir"; Remove-Item -Recurse dist'`, []string{host.Drives + "q/dev/app/dist"}},
		{host.Drives + "q/dev/app", `powershell.exe -c 'cd $where; Remove-Item -Recurse dist'`, nil},
		{"", "powershell.exe -c 'cd Q:\\Old; Get-ChildItem Documents |\n Remove-Item -Recurse'", []string{host.Drives + "q/Old/Documents"}},
		{"", `powershell.exe -c 'Get-ChildItem Q:\Old -Filter *.tmp | Remove-Item -Recurse'`, nil},
		{"", `powershell.exe -c 'Copy-Item -Recurse Q:\Old\Documents E:\x; Remove-Item a.txt'`, nil},
		{"", `powershell.exe -c 'Remove-Item -Recurse Q:\Old\Documents -WhatIf'`, nil},
		{"", `powershell.exe -c '$p = "Q:\Old"; if (Test-Path $p) { Remove-Item $p -Recurse }'`, []string{host.Drives + "q/Old"}},
		{"", `powershell.exe -c '$r = "Q:\Old"; $p = "$r\web"; rm -r "$p\dist", $p\out'`, []string{host.Drives + "q/Old/web/dist", host.Drives + "q/Old/web/out"}},
		{"", `powershell.exe -c '$p = Join-Path "Q:\Old" "web"; Remove-Item -Recurse (Join-Path -Path $p -ChildPath dist)'`, []string{host.Drives + "q/Old/web/dist"}},
		{"", `powershell.exe -c 'Remove-Item -Recurse (Join-Path (Join-Path Q:\Old web) dist)'`, []string{host.Drives + "q/Old/web/dist"}},
		{"", `powershell.exe -c '$all = @("Q:\a", "Q:\b"); foreach ($d in $all) { Remove-Item -Recurse $d }'`, []string{host.Drives + "q/a", host.Drives + "q/b"}},
		{"", "powershell.exe -c 'foreach ($d in \"Q:\\a\", \"Q:\\b\") {\n  Remove-Item -Recurse $d\\out\n}'", []string{host.Drives + "q/a/out", host.Drives + "q/b/out"}},
		{"", `powershell.exe -c '"Q:\a", "Q:\b" | Remove-Item -Recurse'`, []string{host.Drives + "q/a", host.Drives + "q/b"}},
		{"", `powershell.exe -c '$p = "Q:\Old"; cd $p; Remove-Item -Recurse web'`, []string{host.Drives + "q/Old/web"}},
		{"", `powershell.exe -c '$p = "Q:\Old"; $p = Get-Scratch; Remove-Item -Recurse $p'`, nil},
		{"", `powershell.exe -c '$p = "Q:\Old"; $p += Get-Name; Remove-Item -Recurse $p'`, nil},
		{"", `powershell.exe -c '$p = Get-Item "Q:\Old"; Remove-Item -Recurse $p.Parent'`, nil},
		{"", `powershell.exe -c '$p = "Q:\Old"; Remove-Item -Recurse $pq, $env:p'`, nil},
		{"", "powershell.exe -c '$files = @(\n  Join-Path $PSScriptRoot \"a.txt\"\n  Join-Path $root \"b.txt\"\n)'", nil},
		{"", "powershell.exe -c '$a = @(\n  \"--out=\" + $dir\n)\nnpm run build @a'", nil},
		{"", `powershell.exe -c '$name = Get-Name; "$env:TEMP\" + $name | Remove-Item -Recurse -Force'`, nil},
		{"", `powershell.exe -c 'Remove-Item -Recurse (Join-Path -ChildPath web -Path Q:\Old)'`, []string{host.Drives + "q/Old/web"}},
		{"", `powershell.exe -c '$r = "Q:\Old"; foreach ($n in "a", "b") { Remove-Item -Recurse "$r\$n" }'`, []string{host.Drives + "q/Old/a", host.Drives + "q/Old/b"}},
		{"", `powershell.exe -c '$p = "Q:\Old"; function Clear-Out($p) { Remove-Item -Recurse $p }'`, nil},
		{"", `powershell.exe -c '$p = "Q:\Old"; foreach ($p in (Get-Scratch)) { Remove-Item -Recurse $p }'`, nil},
		{"", `powershell.exe -c '$p = "Q:\Old"; $p, $q = Get-Two; Remove-Item -Recurse $p'`, nil},
	} {
		var judged []string
		d := l.decider()
		d.removal = func(_ string, operands []string, _ string) keep.Verdict {
			judged = append(judged, operands...)
			return keep.Verdict{Reason: keep.Outside, Path: operands[0]}
		}
		a := d.decide(request{Command: c.command, Cwd: c.cwd})
		if !slices.Equal(judged, c.judged) || (a.Decision == "deny") != (c.judged != nil) {
			t.Errorf("%s: judged %q and gave %s, want %q", c.command, judged, a.Decision, c.judged)
		}
	}
}
