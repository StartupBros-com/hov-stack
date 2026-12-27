# hov-guard puts this in front of a PowerShell command that can delete folders. PowerShell has
# worked out which folder by the time Remove-Item is called, so this asks about that one, and
# then hands everything to the real Remove-Item.
$global:HovGuardProcess = $null
function global:Remove-Item {
  [CmdletBinding(DefaultParameterSetName = 'Path', SupportsShouldProcess = $true, ConfirmImpact = 'Medium')]
  param(
    [Parameter(ParameterSetName = 'Path', Mandatory = $true, Position = 0, ValueFromPipeline = $true, ValueFromPipelineByPropertyName = $true)][string[]]$Path,
    [Parameter(ParameterSetName = 'LiteralPath', Mandatory = $true, ValueFromPipelineByPropertyName = $true)][Alias('PSPath', 'LP')][string[]]$LiteralPath,
    [string]$Filter, [string[]]$Include, [string[]]$Exclude, [switch]$Recurse, [switch]$Force,
    [Parameter(ValueFromPipelineByPropertyName = $true)][pscredential]$Credential, [string[]]$Stream)
  begin {
    Set-StrictMode -Off # in here
    function Ask($folder) {
      $guard = $global:HovGuardProcess
      if (-not $guard -or $guard.HasExited) {
        $start = New-Object System.Diagnostics.ProcessStartInfo '{program}', '--decide'
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $start.RedirectStandardInput = $start.RedirectStandardOutput = $true
        $start.StandardOutputEncoding = New-Object System.Text.UTF8Encoding $false
        $global:HovGuardProcess = $guard = [System.Diagnostics.Process]::Start($start)
      }
      $line = [System.Text.Encoding]::UTF8.GetBytes((@{ removes = $folder; meant = "$env:HOV_GUARD_REMOVE"; cwd = $PWD.ProviderPath } | ConvertTo-Json -Compress) + "`n")
      $guard.StandardInput.BaseStream.Write($line, 0, $line.Length)
      $guard.StandardInput.BaseStream.Flush()
      $guard.StandardOutput.ReadLine() | ConvertFrom-Json
    }
    $real = $ExecutionContext.InvokeCommand.GetCommand('Microsoft.PowerShell.Management\Remove-Item', 'Cmdlet')
    $run = { & $real @PSBoundParameters }.GetSteppablePipeline($MyInvocation.CommandOrigin)
    $run.Begin($PSCmdlet)
  }
  process {
    $names = if ($WhatIfPreference) { } elseif ($LiteralPath) { $LiteralPath } else {
      foreach ($name in $Path) {
        # What a \* stands for is asked about as the folder that holds it.
        if ($name -notmatch '[\\/]\*(\.\*)?$' -and [WildcardPattern]::ContainsWildcardCharacters($name)) {
          (Resolve-Path -Path $name -ErrorAction SilentlyContinue).ProviderPath
        } else { $name }
      }
    }
    foreach ($name in $names) {
      $provider = $drive = $null
      try { $folder = $PSCmdlet.SessionState.Path.GetUnresolvedProviderPathFromPSPath($name, [ref]$provider, [ref]$drive) } catch { continue }
      if ($provider.Name -ne 'FileSystem' -or -not ($folder -match '\.vhdx?$' -or $Recurse -and ($folder -match '\*$' -or [System.IO.Directory]::Exists($folder)))) { continue }
      try { $said = Ask $folder } catch { $said = $null }
      if ($said.decision -ne 'allow') {
        $why = if ($said) { $said.message } else { "hov-guard could not check the delete of $folder, so nothing was removed. Tell the user." }
        [Console]::Error.WriteLine($why) # a -ErrorAction or a catch can swallow the error itself
        $refused = New-Object System.InvalidOperationException "hov-guard did not let this remove $folder"
        $PSCmdlet.ThrowTerminatingError((New-Object System.Management.Automation.ErrorRecord $refused, 'HovGuard', 'PermissionDenied', $folder))
      }
    }
    $run.Process($_)
  }
  end { $run.End() }
}
