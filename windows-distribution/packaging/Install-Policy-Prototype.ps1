#Requires -Version 5.1
<#
.SYNOPSIS
  Inert design example only; does not install policy or contact Intune/Entra/Bifrost/MCP.
.DESCRIPTION
  A future elevated machine-policy installer must validate the signed policy, write only to the approved
  machine-wide location with administrators-only write ACLs, and deny standard-user replacement. Per-user OAuth
  tokens and provider/MCP keys must never be parameters, environment variables, logs, or policy files.
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [Parameter(Mandatory)]
    [string]$PolicyPath,
    [Parameter(Mandatory)]
    [string]$ApprovedMachinePolicyDirectory
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
Write-Warning 'Prototype only: no policy was installed and no cloud service was contacted.'
Write-Output (@{
    policyPath = $PolicyPath
    approvedMachinePolicyDirectory = $ApprovedMachinePolicyDirectory
    changed = $false
    credentialsAccepted = $false
} | ConvertTo-Json -Compress)
