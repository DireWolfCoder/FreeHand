#Requires -Version 5.1
<#
.SYNOPSIS
  Inert design example for prototype-owned cleanup; not an installer or a deployed uninstall command.
.DESCRIPTION
  Stops only processes explicitly started by a future prototype launcher, then calls the reviewed cleanup
  implementation. It does not delete Freehand sessions, settings, auth.json, WSL state, or arbitrary directories.
  This script intentionally has no executable cleanup implementation yet and exits without changing the system.
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$StateParent = (Join-Path $env:LOCALAPPDATA 'FreehandDistributionPrototype'),
    [string]$ManifestPath = (Join-Path $PSScriptRoot '..\examples\uninstall-manifest.json')
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Fail closed until a Windows cleanup adapter and its native tests exist. In particular, do not replace this with
# Remove-Item -Recurse -Force: unlisted files and reparse points must be retained and reported.
Write-Warning 'Prototype only: no files or processes were changed. A reviewed Windows cleanup adapter is required.'
Write-Output (@{
    stateParent = $StateParent
    manifestPath = $ManifestPath
    changed = $false
    userDataRemoved = $false
} | ConvertTo-Json -Compress)
