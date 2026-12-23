# Tests for the Windows Codex app skill bridge. Runs on Linux or Windows PowerShell 7 and needs
# nothing installed: the real run finds its skills in WSL, so the copy step is exercised by
# loading the bridge's own functions and handing them a throwaway skill.
$ErrorActionPreference = "Stop"
$windowsRoot = Split-Path -Parent (Split-Path -Parent $PSCommandPath)
$bridge = Join-Path $windowsRoot "sync-claude-skills-to-codex.ps1"
$failures = [System.Collections.Generic.List[string]]::new()
$passed = 0

function Assert-That {
    param([bool]$Condition, [string]$Name, [string]$Detail = "")
    if ($Condition) { $script:passed++; Write-Output "ok - $Name" }
    else { $script:failures.Add("not ok - $Name$([Environment]::NewLine)$Detail") }
}

$temp = Join-Path ([System.IO.Path]::GetTempPath()) ("codex-bridge-test-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $temp | Out-Null
try {
    # The whole script, for a user who has none of the skills: it names each one and, under
    # -Check, creates nothing. Linux PowerShell cannot resolve the WSL share, so Windows only.
    if ([System.OperatingSystem]::IsWindows()) {
        $absentRoot = Join-Path $temp "absent-root"
        $check = @(& (Join-Path $PSHOME "pwsh.exe") -NoLogo -NoProfile -NonInteractive -File $bridge -WslUser "no-such-user" -CodexSkillsRoot $absentRoot -SkipCommandLink -Check 2>&1) -join [Environment]::NewLine
        $checkExit = $LASTEXITCODE
        Assert-That ($checkExit -eq 1 -and ([regex]::Matches($check, "source-missing")).Count -eq 3) "a missing skill is reported by name and fails the run" $check
        Assert-That (-not (Test-Path -LiteralPath $absentRoot)) "-Check creates no destination root" $check
    }
    else { Write-Output "skip - the whole-script check needs Windows" }

    $tokens = $null; $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($bridge, [ref]$tokens, [ref]$errors)
    Assert-That ($errors.Count -eq 0) "the bridge parses" ($errors -join [Environment]::NewLine)
    foreach ($function in $ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)) {
        . ([scriptblock]::Create($function.Extent.Text))
    }
    $bridgeId = "dotfiles-codex-skill-bridge"
    $legacyBridgeId = "sync-claude-skills-to-codex"
    $generatedCopyMarker = ".codex-skill-source.json"
    $WslDistro = "Ubuntu"
    $WslUser = "test"

    # The lookup, against a throwaway home in place of the WSL share.
    function ConvertTo-WslUnc { param([string]$LinuxPath) return Join-Path $temp $LinuxPath.TrimStart("/") }
    $eater = Join-Path $temp "home/test/.claude/skills/token-eater"
    New-Item -ItemType Directory -Force -Path $eater | Out-Null
    Set-Content -LiteralPath (Join-Path $eater "SKILL.md") -Value "eat" -NoNewline
    $found = @(Get-SkillSources)
    Assert-That (($found.Name -join ",") -eq "token-eater,ce-plan,ce-code-review") "the bridge offers its three skills" ($found.Name -join ",")
    Assert-That ((Get-FileSystemPath $found[0].Source) -eq (Get-FileSystemPath $eater) -and -not $found[1].Source) "an installed skill is found and an absent one has no source" ($found | Out-String)

    $source = Join-Path $temp "source/ce-plan"
    $root = Join-Path $temp "codex-skills"
    New-Item -ItemType Directory -Force -Path (Join-Path $source "references"), $root | Out-Null
    Set-Content -LiteralPath (Join-Path $source "SKILL.md") -Value "first" -NoNewline
    Set-Content -LiteralPath (Join-Path $source "references/a.md") -Value "a" -NoNewline
    $copy = Join-Path $root "ce-plan"

    $Check = $true
    $status = Sync-SkillCopy -Name "ce-plan" -Source $source -Root $root
    Assert-That ($status -eq "missing" -and -not (Test-Path -LiteralPath $copy)) "-Check reports a missing copy and makes none" $status
    $Check = $false
    $status = Sync-SkillCopy -Name "ce-plan" -Source $source -Root $root
    Assert-That ($status -eq "copied-alias" -and (Get-Content -LiteralPath (Join-Path $copy "references/a.md") -Raw) -eq "a") "a skill is copied whole" $status
    $status = Sync-SkillCopy -Name "ce-plan" -Source $source -Root $root
    Assert-That ($status -eq "unchanged") "an identical copy is left alone" $status

    Set-Content -LiteralPath (Join-Path $source "SKILL.md") -Value "second" -NoNewline
    $Check = $true
    $status = Sync-SkillCopy -Name "ce-plan" -Source $source -Root $root
    Assert-That ($status -eq "drift" -and (Get-Content -LiteralPath (Join-Path $copy "SKILL.md") -Raw) -eq "first") "-Check reports a stale copy without touching it" $status
    $Check = $false
    $status = Sync-SkillCopy -Name "ce-plan" -Source $source -Root $root
    Assert-That ($status -eq "copied-alias" -and (Get-Content -LiteralPath (Join-Path $copy "SKILL.md") -Raw) -eq "second") "a stale copy is replaced" $status

    $own = Join-Path $root "ce-code-review"
    New-Item -ItemType Directory -Path $own | Out-Null
    Set-Content -LiteralPath (Join-Path $own "mine.md") -Value "preserve" -NoNewline
    $status = Sync-SkillCopy -Name "ce-code-review" -Source $source -Root $root 3>$null
    Assert-That ($status -eq "unmanaged" -and (Get-Content -LiteralPath (Join-Path $own "mine.md") -Raw) -eq "preserve") "a folder the bridge did not make is left alone" $status

    $refused = $false
    try { Sync-SkillCopy -Name "../outside" -Source $source -Root $root | Out-Null } catch { $refused = $_.Exception.Message -match "outside the Codex skills root" }
    Assert-That ($refused -and -not (Test-Path -LiteralPath (Join-Path $temp "outside"))) "a name that leaves the skills root is refused"
}
finally {
    Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
}

if ($failures.Count -gt 0) {
    $failures | ForEach-Object { Write-Output $_ }
    exit 1
}
Write-Output "ALL PASS ($passed)"
