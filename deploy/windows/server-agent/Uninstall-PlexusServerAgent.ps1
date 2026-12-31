#Requires -Version 5.1
#Requires -RunAsAdministrator
<#
.SYNOPSIS
Stop and remove the Plexus server service, files and token. Run from the
signed package. -KeepConfig retains only config.json for a reinstall.
#>
[CmdletBinding()]
param([switch]$KeepConfig)

$ErrorActionPreference = 'Stop'
$installer = Join-Path $PSScriptRoot 'Install-PlexusServerAgent.ps1'
$self = Get-AuthenticodeSignature -LiteralPath $PSCommandPath
$setup = Get-AuthenticodeSignature -LiteralPath $installer
if ($self.Status -ne 'Valid' -or $setup.Status -ne 'Valid' -or
    $setup.SignerCertificate.Thumbprint -ne $self.SignerCertificate.Thumbprint) {
    throw 'Use an intact signed package to remove the service.'
}
& $installer -Remove -KeepConfig:$KeepConfig
