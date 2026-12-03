<#
.SYNOPSIS
Conditionally signs and verifies a Windows PE binary with Authenticode (Etapa 3.24 / R-75, D-01).

.DESCRIPTION
When ORIN_CODESIGN_PFX is configured, signs the target binary with SHA-256 + RFC 3161 timestamp
and verifies the signature using `signtool verify /pa /all /tw`.
When ORIN_CODESIGN_PFX is not set, emits a clear warning and returns exit code 0 so forks and
local/unsigned builds keep working until the signing certificate is provided.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [string]$TargetPath
)

$ErrorActionPreference = 'Stop'

if (-not (Test-Path -LiteralPath $TargetPath)) {
    throw "Target binary not found for Authenticode signing: $TargetPath"
}

$pfx = $env:ORIN_CODESIGN_PFX
if ([string]::IsNullOrWhiteSpace($pfx)) {
    Write-Warning "Skipping Authenticode signing for '$TargetPath' (ORIN_CODESIGN_PFX is not set)."
    exit 0
}

if (-not (Test-Path -LiteralPath $pfx)) {
    throw "ORIN_CODESIGN_PFX is set but file does not exist: $pfx"
}

$signtool = Get-Command signtool.exe -ErrorAction SilentlyContinue
if (-not $signtool) {
    $signtool = Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin" -Recurse -Filter signtool.exe -ErrorAction SilentlyContinue |
        Where-Object { $_.FullName -like '*x64*' } | Select-Object -Last 1
}
if (-not $signtool) {
    throw 'ORIN_CODESIGN_PFX is set but signtool.exe was not found.'
}

$signtoolPath = if ($signtool -is [System.Management.Automation.ApplicationInfo]) { $signtool.Source } else { $signtool.FullName }
$pass = $env:ORIN_CODESIGN_PASSWORD

& $signtoolPath sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /f $pfx /p $pass $TargetPath
if ($LASTEXITCODE -ne 0) {
    throw "signtool sign failed for '$TargetPath' (exit $LASTEXITCODE)."
}

& $signtoolPath verify /pa /all /tw $TargetPath
if ($LASTEXITCODE -ne 0) {
    throw "signtool verify /pa /all /tw failed for '$TargetPath' (exit $LASTEXITCODE)."
}

Write-Host "Authenticode signed and verified: $TargetPath"
exit 0
