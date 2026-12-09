param(
  [ValidateSet('wsl', 'windows')]
  [string]$PathStyle = 'wsl'
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Convert-PathStyle {
  param([Parameter(Mandatory = $true)][string]$WindowsPath)

  if ($PathStyle -eq 'windows') {
    return $WindowsPath
  }

  $normalized = $WindowsPath -replace '\\', '/'
  if ($normalized -match '^(?<drive>[A-Za-z]):(?<rest>/.*)$') {
    return ('/mnt/{0}{1}' -f $Matches.drive.ToLower(), $Matches.rest)
  }

  return $normalized
}

try {
  $image = Get-Clipboard -Format Image -ErrorAction SilentlyContinue
  if ($image) {
    Add-Type -AssemblyName System.Drawing | Out-Null

    $dir = Join-Path $env:USERPROFILE 'AppData\Local\Temp\wezterm-clipboard'
    New-Item -ItemType Directory -Path $dir -Force | Out-Null

    $timestamp = Get-Date -Format 'yyyyMMdd_HHmmss_fff'
    $winPath = Join-Path $dir ("clip_{0}.png" -f $timestamp)
    $image.Save($winPath, [System.Drawing.Imaging.ImageFormat]::Png)

    if ($image -is [System.IDisposable]) {
      $image.Dispose()
    }

    [Console]::Out.Write((Convert-PathStyle -WindowsPath $winPath))
    exit 0
  }

  $text = Get-Clipboard -Raw -ErrorAction SilentlyContinue
  if ($null -ne $text) {
    [Console]::Out.Write([string]$text)
  }
}
catch {
  Write-Error $_
  exit 1
}
