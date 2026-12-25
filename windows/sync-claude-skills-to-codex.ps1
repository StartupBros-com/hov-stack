# dotfiles-codex-skill-bridge
[CmdletBinding()]
param(
    [string]$WslDistro = "Ubuntu",
    [string]$WslUser = $env:USERNAME,
    [switch]$Check,
    # Backward-compatible no-ops for the pre-dotfiles bridge command.
    [switch]$IncludeWslPowerSkills,
    [switch]$ForceRelink,
    # A Linux path is translated to its WSL UNC form when this script runs on Windows.
    [string]$CodexSkillsRoot,
    [switch]$SkipCommandLink
)

$ErrorActionPreference = "Stop"

$bridgeId = "dotfiles-codex-skill-bridge"
$legacyBridgeId = "sync-claude-skills-to-codex"
$generatedCopyMarker = ".codex-skill-source.json"

function ConvertTo-WslUnc {
    param([Parameter(Mandatory = $true)][string]$LinuxPath)

    $windowsPath = $LinuxPath.TrimStart("/").Replace("/", "\")
    return "\\wsl.localhost\$WslDistro\$windowsPath"
}

function Resolve-BridgePath {
    param([Parameter(Mandatory = $true)][string]$Path)

    # Native pwsh tests deliberately use temporary POSIX paths. Windows cannot read
    # those paths directly, so use the WSL share there instead.
    if ([System.OperatingSystem]::IsWindows() -and $Path.StartsWith("/") -and -not (Test-Path -LiteralPath $Path)) {
        return ConvertTo-WslUnc $Path
    }
    return $Path
}

function Get-FileSystemPath {
    param([Parameter(Mandatory = $true)][string]$Path)

    return (Resolve-Path -LiteralPath $Path -ErrorAction Stop).ProviderPath
}

function Normalize-LinkTarget {
    param([AllowNull()][string]$Target)

    if (-not $Target) { return "" }
    return ($Target -replace '^Microsoft\.PowerShell\.Core\\FileSystem::', '').TrimEnd("\", "/")
}

function Test-ManagedLinkTarget {
    param(
        [Parameter(Mandatory = $true)][string]$Name,
        [AllowNull()][string]$Target
    )

    $normalizedTarget = Normalize-LinkTarget $Target
    $wslHome = Normalize-LinkTarget (ConvertTo-WslUnc "/home/$WslUser")
    return $normalizedTarget.StartsWith("$wslHome\", [StringComparison]::OrdinalIgnoreCase) -and
        ((Split-Path -Leaf $normalizedTarget) -eq $Name)
}

function Assert-SafeDestination {
    param(
        [Parameter(Mandatory = $true)][string]$Destination,
        [Parameter(Mandatory = $true)][string]$Root
    )

    $rootPath = [System.IO.Path]::GetFullPath($Root).TrimEnd("\", "/")
    $parent = [System.IO.Path]::GetFullPath((Split-Path -Parent $Destination)).TrimEnd("\", "/")
    if (-not $parent.Equals($rootPath, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing to manage a path outside the Codex skills root: $Destination"
    }
}

function Get-LatestCompoundEngineeringRoot {
    $compoundRoot = ConvertTo-WslUnc "/home/$WslUser/.claude/plugins/cache/every-marketplace/compound-engineering"
    if (-not (Test-Path -LiteralPath $compoundRoot)) { return $null }

    return Get-ChildItem -LiteralPath $compoundRoot -Directory -Force |
        Where-Object {
            (Test-Path -LiteralPath (Join-Path $_.FullName "skills\ce-plan\SKILL.md")) -and
            (Test-Path -LiteralPath (Join-Path $_.FullName "skills\ce-code-review\SKILL.md"))
        } |
        Sort-Object @{ Expression = { try { [version]$_.Name } catch { [version]"0.0.0" } } } -Descending |
        Select-Object -First 1
}

function Get-SkillSources {
    $sources = @()
    $wslHome = "/home/$WslUser"
    $tokenEaterCandidates = @(
        (ConvertTo-WslUnc "$wslHome/SITES/hov-stack/plugins/token-eater/skills/token-eater"),
        (ConvertTo-WslUnc "$wslHome/.claude/skills/token-eater")
    )
    $tokenEaterSource = $tokenEaterCandidates |
        Where-Object { Test-Path -LiteralPath (Join-Path $_ "SKILL.md") } |
        Select-Object -First 1
    $sources += [PSCustomObject]@{
        Name = "token-eater"; Source = $tokenEaterSource; Origin = "token-eater-repo"
    }

    $compoundRoot = Get-LatestCompoundEngineeringRoot
    foreach ($name in @("ce-plan", "ce-code-review")) {
        $sources += [PSCustomObject]@{
            Name = $name
            Source = if ($compoundRoot) { Join-Path $compoundRoot.FullName "skills\$name" } else { $null }
            Origin = "compound-engineering"
        }
    }
    return $sources
}

function Get-SkillFingerprint {
    param([Parameter(Mandatory = $true)][string]$Root, [string[]]$ExcludeNames = @())

    $rootPath = (Get-FileSystemPath $Root).TrimEnd("\", "/")
    $prefix = "$rootPath$([System.IO.Path]::DirectorySeparatorChar)"
    $entries = Get-ChildItem -LiteralPath $rootPath -Recurse -File -Force |
        Where-Object { $_.Name -notin $ExcludeNames } |
        Sort-Object FullName |
        ForEach-Object {
            $filePath = Normalize-LinkTarget $_.FullName
            $relativePath = $filePath.Substring($prefix.Length).Replace("\", "/")
            $hash = (Get-FileHash -LiteralPath $filePath -Algorithm SHA256).Hash
            "$relativePath`0$hash"
        }
    $bytes = [System.Text.Encoding]::UTF8.GetBytes(($entries -join "`n"))
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { return ([System.BitConverter]::ToString($sha.ComputeHash($bytes))).Replace("-", "").ToLowerInvariant() }
    finally { $sha.Dispose() }
}

function Get-DestinationState {
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][string]$Destination)

    if (-not (Test-Path -LiteralPath $Destination)) { return "missing" }
    $existing = Get-Item -LiteralPath $Destination -Force
    if ($existing.LinkType) {
        $target = Normalize-LinkTarget (($existing.Target | Select-Object -First 1))
        if (Test-ManagedLinkTarget -Name $Name -Target $target) { return "managed-link" }
        return "unmanaged"
    }
    $markerPath = Join-Path $Destination $generatedCopyMarker
    if (Test-Path -LiteralPath $markerPath) {
        try {
            $marker = Get-Content -LiteralPath $markerPath -Raw | ConvertFrom-Json
            if ($marker.generatedBy -in @($bridgeId, $legacyBridgeId)) { return "managed-copy" }
        } catch { }
    }
    return "unmanaged"
}

function Sync-SkillCopy {
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][string]$Source, [Parameter(Mandatory = $true)][string]$Root)

    $sourcePath = Get-FileSystemPath $Source
    $sourceFingerprint = Get-SkillFingerprint -Root $sourcePath
    $destination = Join-Path $Root $Name
    Assert-SafeDestination -Destination $destination -Root $Root
    $state = Get-DestinationState -Name $Name -Destination $destination
    if ($state -eq "unmanaged") { Write-Warning "Unmanaged destination already exists; leaving it alone: $destination"; return "unmanaged" }
    if ($state -eq "managed-link") {
        if ($Check) { return "drift" }
        Remove-Item -LiteralPath $destination -Force
    }
    elseif ($state -eq "managed-copy") {
        $marker = Get-Content -LiteralPath (Join-Path $destination $generatedCopyMarker) -Raw | ConvertFrom-Json
        $destinationFingerprint = Get-SkillFingerprint -Root $destination -ExcludeNames @($generatedCopyMarker)
        if ($destinationFingerprint -eq $sourceFingerprint -and (Normalize-LinkTarget $marker.source).Equals((Normalize-LinkTarget $sourcePath), [StringComparison]::OrdinalIgnoreCase)) { return "unchanged" }
        if ($Check) { return "drift" }
        Remove-Item -LiteralPath $destination -Recurse -Force
    }
    elseif ($Check) { return "missing" }

    Copy-Item -LiteralPath $sourcePath -Destination $destination -Recurse -Force
    [PSCustomObject]@{ generatedBy = $bridgeId; source = $sourcePath; sourceFingerprint = $sourceFingerprint; syncedAt = (Get-Date).ToString("o") } |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $destination $generatedCopyMarker) -Encoding UTF8
    return "copied-alias"
}

function Install-CommandLink {
    if ($Check) { return }
    $commandDir = Join-Path ([Environment]::GetFolderPath("UserProfile")) ".codex\bin"
    $commandPath = Join-Path $commandDir "sync-claude-skills-to-codex.ps1"
    New-Item -ItemType Directory -Force -Path $commandDir | Out-Null
    $invokedPath = [System.IO.Path]::GetFullPath($PSCommandPath)
    if ($invokedPath.Equals([System.IO.Path]::GetFullPath($commandPath), [StringComparison]::OrdinalIgnoreCase)) { return }
    $sourcePath = Get-FileSystemPath $PSCommandPath
    if (Test-Path -LiteralPath $commandPath) {
        $existing = Get-Item -LiteralPath $commandPath -Force
        if (-not $existing.LinkType) { Write-Warning "A real command file already exists; leaving it alone: $commandPath"; return }
        $target = Normalize-LinkTarget (($existing.Target | Select-Object -First 1))
        if ($target.Equals((Normalize-LinkTarget $sourcePath), [StringComparison]::OrdinalIgnoreCase)) { return }
        if ($target -notlike "*\dotfiles\windows\sync-claude-skills-to-codex.ps1") { Write-Warning "Unmanaged command link already exists; leaving it alone: $commandPath"; return }
        Remove-Item -LiteralPath $commandPath -Force
    }
    New-Item -ItemType SymbolicLink -Path $commandPath -Target $sourcePath | Out-Null
}

$codexRoot = if ($CodexSkillsRoot) { Resolve-BridgePath $CodexSkillsRoot } else { Join-Path ([Environment]::GetFolderPath("UserProfile")) ".agents\skills" }

# -Check changes nothing: no root creation, command link, removal or copy.
if (-not $Check) {
    New-Item -ItemType Directory -Force -Path $codexRoot | Out-Null
    if (-not $SkipCommandLink) { Install-CommandLink }
}

$results = foreach ($skill in Get-SkillSources) {
    if (-not $skill.Source -or -not (Test-Path -LiteralPath (Join-Path $skill.Source "SKILL.md"))) {
        [PSCustomObject]@{ Name = $skill.Name; Status = "source-missing"; Origin = $skill.Origin; Source = $skill.Source }
        continue
    }
    $status = Sync-SkillCopy -Name $skill.Name -Source $skill.Source -Root $codexRoot
    [PSCustomObject]@{ Name = $skill.Name; Status = $status; Origin = $skill.Origin; Source = Get-FileSystemPath $skill.Source }
}
$results | Sort-Object Name | Format-Table -AutoSize
$badStatuses = @("drift", "missing", "source-missing", "unmanaged")
$bad = @($results | Where-Object { $_.Status -in $badStatuses })
if ($bad.Count -gt 0) { exit 1 }
