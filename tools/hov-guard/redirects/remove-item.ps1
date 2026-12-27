# hov-guard puts this in front of a PowerShell command that can delete folders. PowerShell has
# worked out which folder by the time Remove-Item is called, so this asks about that one, and
# then hands everything to the real Remove-Item. The names in here are long because
# Remove-Item Variable:x means the x of whoever calls it.
$global:HovGuardProcess = $null
function global:Remove-Item {
  [CmdletBinding(DefaultParameterSetName = 'Path', SupportsShouldProcess = $true, ConfirmImpact = 'Medium')]
  param(
    [Parameter(ParameterSetName = 'Path', Mandatory = $true, Position = 0, ValueFromPipeline = $true, ValueFromPipelineByPropertyName = $true)][string[]]$Path,
    [Parameter(ParameterSetName = 'LiteralPath', Mandatory = $true, ValueFromPipelineByPropertyName = $true)][Alias('PSPath', 'LP')][string[]]$LiteralPath,
    [string]$Filter, [string[]]$Include, [string[]]$Exclude, [switch]$Recurse, [switch]$Force,
    [Parameter(ValueFromPipelineByPropertyName = $true)][pscredential]$Credential, [string[]]$Stream, [switch]$DeleteKey)
  begin {
    Set-StrictMode -Off # in here
    function HovGuardAsk($hgFolder) {
      $hgGuard = $global:HovGuardProcess
      if (-not $hgGuard -or $hgGuard.HasExited) {
        $hgStart = New-Object System.Diagnostics.ProcessStartInfo '{program}', '--decide'
        $hgStart.UseShellExecute = $false
        $hgStart.CreateNoWindow = $hgStart.RedirectStandardInput = $hgStart.RedirectStandardOutput = $true
        $hgStart.StandardOutputEncoding = New-Object System.Text.UTF8Encoding $false
        $global:HovGuardProcess = $hgGuard = [System.Diagnostics.Process]::Start($hgStart)
      }
      $hgLine = [System.Text.Encoding]::UTF8.GetBytes((@{ removes = $hgFolder; meant = "$env:HOV_GUARD_REMOVE"; cwd = $PWD.ProviderPath } | ConvertTo-Json -Compress) + "`n")
      $hgGuard.StandardInput.BaseStream.Write($hgLine, 0, $hgLine.Length)
      $hgGuard.StandardInput.BaseStream.Flush()
      $hgAnswer = $hgGuard.StandardOutput.ReadLineAsync()
      if (-not $hgAnswer.Wait(20000)) { $hgGuard.Kill(); return }
      $hgAnswer.Result | ConvertFrom-Json
    }
    $hgReal = $ExecutionContext.InvokeCommand.GetCommand('Microsoft.PowerShell.Management\Remove-Item', 'Cmdlet')
    $hgRun = { & $hgReal @PSBoundParameters }.GetSteppablePipeline($MyInvocation.CommandOrigin)
    $hgRun.Begin($PSCmdlet)
  }
  process {
    # Remove-Item a\* -Filter *.txt deletes all of a, -Include * leaves nothing out either, and
    # -Exclude .git next to nothing.
    $hgNarrowed = @{}
    if ($Include -and -not ($Include -notmatch '[^*?.]')) {
      foreach ($hgOne in 'Include', 'Exclude') { if ($PSBoundParameters.ContainsKey($hgOne)) { $hgNarrowed[$hgOne] = $PSBoundParameters[$hgOne] } }
    }
    $hgNames = if ($WhatIfPreference) { } elseif ($LiteralPath) { $LiteralPath } else {
      foreach ($hgName in $Path) {
        # Everything in a folder is asked about as that folder with a \* behind it.
        $hgIn = if ($hgNarrowed.Count) { $hgName } else { $hgName -replace '^[*?]*\*[*?]*(\.\*)?$', '.\*' -replace '[\\/][*?]*\*[*?]*(\.\*)?$', '' }
        if ($hgName -notmatch '[*?\[`]' -or $hgIn -match '(^|:)$') { $hgName } else {
          $hgAll = if ($hgIn -ne $hgName) { '\*' } else { '' }
          Get-Item -Path $hgIn -Force:($Force -or $hgAll) @hgNarrowed -ErrorAction SilentlyContinue | ForEach-Object { $_.PSPath + $hgAll }
        }
      }
    }
    foreach ($hgName in $hgNames) {
      $hgProvider = $hgDrive = $null
      try { $hgFolder = $PSCmdlet.SessionState.Path.GetUnresolvedProviderPathFromPSPath($hgName, [ref]$hgProvider, [ref]$hgDrive) } catch { continue }
      if ($hgProvider.Name -ne 'FileSystem' -or -not ($hgFolder -match '\.vhdx?$' -or ($Recurse -and -not [System.IO.File]::Exists($hgFolder)))) { continue }
      try { $hgSaid = HovGuardAsk $hgFolder } catch { $hgSaid = $null }
      if ($hgSaid.decision -ne 'allow') {
        $hgWhy = if ($hgSaid) { $hgSaid.message } else { "hov-guard could not check the delete of $hgFolder, so nothing was removed. Tell the user." }
        [Console]::Error.WriteLine($hgWhy) # a -ErrorAction or a catch can swallow the error itself
        $hgRefused = New-Object System.InvalidOperationException "hov-guard did not let this remove $hgFolder"
        $PSCmdlet.ThrowTerminatingError((New-Object System.Management.Automation.ErrorRecord $hgRefused, 'HovGuard', 'PermissionDenied', $hgFolder))
      }
    }
    $hgRun.Process($_)
  }
  end { $hgRun.End() }
}
