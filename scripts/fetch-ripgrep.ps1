[CmdletBinding()]
param(
    [switch]$Force
)

$ErrorActionPreference = 'Stop'

$RIPGREP_VERSION = '14.1.1'
$RIPGREP_TARGET = 'x86_64-pc-windows-msvc'
$RIPGREP_ARCHIVE = "ripgrep-$RIPGREP_VERSION-$RIPGREP_TARGET.zip"
$RIPGREP_URL = "https://github.com/BurntSushi/ripgrep/releases/download/$RIPGREP_VERSION/$RIPGREP_ARCHIVE"
$RIPGREP_SHA256 = 'd0f534024c42afd6cb4d38907c25cd2b249b79bbe6cc1dbee8e3e37c2b6e25a1'
$EXPECTED_MEMBER = "ripgrep-$RIPGREP_VERSION-$RIPGREP_TARGET/rg.exe"

$root = Split-Path -Parent $PSScriptRoot
$vendorDir = Join-Path $root 'packaging\vendor\ripgrep'
$targetBinary = Join-Path $vendorDir 'rg.exe'
$versionFile = Join-Path $vendorDir '.version'

function Get-FileSha256Hex {
    param([Parameter(Mandatory)][string]$Path)
    $sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [System.IO.File]::OpenRead($Path)
        try {
            $hashBytes = $sha256.ComputeHash($stream)
        }
        finally {
            $stream.Dispose()
        }
        return ([System.BitConverter]::ToString($hashBytes) -replace '-', '').ToLowerInvariant()
    }
    finally {
        $sha256.Dispose()
    }
}

function Test-IsRegularNonSymlinkFile {
    param([Parameter(Mandatory)][string]$Path)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return $false
    }
    $item = Get-Item -LiteralPath $Path -Force
    if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
        return $false
    }
    return ($item.Length -gt 0)
}

function Get-RipgrepVersionLine {
    param([Parameter(Mandatory)][string]$BinaryPath)
    try {
        $global:LASTEXITCODE = 0
        $output = & $BinaryPath --version 2>$null
        if ($LASTEXITCODE -ne 0) {
            return $null
        }
        $firstLine = ($output | Select-Object -First 1)
        if ($null -eq $firstLine) {
            return $null
        }
        $trimmed = $firstLine.ToString().Trim()
        if ($trimmed -match "^ripgrep $([regex]::Escape($RIPGREP_VERSION))(\s|$)") {
            return $trimmed
        }
        return $null
    }
    catch {
        return $null
    }
}

function Move-AtomicFile {
    param(
        [Parameter(Mandatory)][string]$SourcePath,
        [Parameter(Mandatory)][string]$DestinationPath
    )
    if (Test-Path -LiteralPath $DestinationPath) {
        $existing = Get-Item -LiteralPath $DestinationPath -Force
        if (($existing.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            Remove-Item -LiteralPath $DestinationPath -Force
            [System.IO.File]::Move($SourcePath, $DestinationPath)
            return
        }
        if (($existing.Attributes -band [System.IO.FileAttributes]::ReadOnly) -ne 0) {
            $existing.Attributes = $existing.Attributes -band (-bnot [System.IO.FileAttributes]::ReadOnly)
        }
        [System.IO.File]::Replace($SourcePath, $DestinationPath, [NullString]::Value)
    }
    else {
        # Broken symlinks return $false from Test-Path; remove reparse entry safely before Move.
        try {
            $existing = Get-Item -LiteralPath $DestinationPath -Force -ErrorAction Stop
            if (($existing.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                Remove-Item -LiteralPath $DestinationPath -Force
            }
        }
        catch [System.Management.Automation.ItemNotFoundException] {
            # Destination genuinely does not exist.
        }
        [System.IO.File]::Move($SourcePath, $DestinationPath)
    }
}

if (-not $Force -and (Test-IsRegularNonSymlinkFile -Path $targetBinary) -and (Test-IsRegularNonSymlinkFile -Path $versionFile)) {
    try {
        $currentStamp = (Get-Content -LiteralPath $versionFile -Raw).Trim()
        $parts = $currentStamp -split '\s+'
        if ($parts.Length -eq 3 -and $parts[0] -eq $RIPGREP_VERSION -and $parts[1] -eq $RIPGREP_SHA256 -and $parts[2] -match '^[0-9a-f]{64}$') {
            $actualBinHash = Get-FileSha256Hex -Path $targetBinary
            if ($actualBinHash -eq $parts[2]) {
                $cachedVer = Get-RipgrepVersionLine -BinaryPath $targetBinary
                if ($null -ne $cachedVer) {
                    Write-Host "ripgrep $RIPGREP_VERSION already present at $targetBinary"
                    exit 0
                }
            }
        }
    }
    catch {
        # Fall through and reinstall cleanly
    }
    Write-Warning "Cached ripgrep failed integrity/version check; reinstalling..."
}

Add-Type -AssemblyName System.IO.Compression.FileSystem

$runId = [System.Guid]::NewGuid().ToString('N')
$downloadDir = Join-Path ([System.IO.Path]::GetTempPath()) ("orin-ripgrep-dl-" + $runId)
$extractDir = Join-Path ([System.IO.Path]::GetTempPath()) ("orin-ripgrep-ex-" + $runId)
$stagedBinary = $null
$stagedVersion = $null

New-Item -ItemType Directory -Force -Path $downloadDir | Out-Null
New-Item -ItemType Directory -Force -Path $extractDir | Out-Null

try {
    $archivePath = Join-Path $downloadDir $RIPGREP_ARCHIVE
    Write-Host "Downloading ripgrep $RIPGREP_VERSION from $RIPGREP_URL"
    Invoke-WebRequest -Uri $RIPGREP_URL -OutFile $archivePath -UseBasicParsing

    $actualHash = Get-FileSha256Hex -Path $archivePath
    if ($actualHash -ne $RIPGREP_SHA256) {
        throw "SHA-256 mismatch for $RIPGREP_ARCHIVE. Expected $RIPGREP_SHA256, got $actualHash."
    }

    $extractedBinary = Join-Path $extractDir 'rg.exe'
    $zip = [System.IO.Compression.ZipFile]::OpenRead($archivePath)
    try {
        $targetEntry = $null
        $matchCount = 0
        foreach ($entry in $zip.Entries) {
            $normalized = $entry.FullName -replace '\\', '/'
            $segments = $normalized -split '/'
            if ($normalized.StartsWith('/') -or ($normalized -match '^[A-Za-z]:') -or ($segments -contains '..')) {
                throw "Refusing unsafe archive member path: $($entry.FullName)"
            }
            $unixMode = ([int64]$entry.ExternalAttributes -shr 16) -band 0xF000
            if ($unixMode -eq 0xA000) {
                throw "Refusing symlink entry inside archive: $($entry.FullName)"
            }
            if ($normalized -ceq $EXPECTED_MEMBER) {
                $matchCount++
                $targetEntry = $entry
            }
        }

        if ($matchCount -ne 1 -or $null -eq $targetEntry) {
            throw "Expected exact archive member '$EXPECTED_MEMBER' not found (matches=$matchCount) inside $RIPGREP_ARCHIVE."
        }
        if ($targetEntry.Length -le 0) {
            throw "Archive member '$EXPECTED_MEMBER' is empty inside $RIPGREP_ARCHIVE."
        }

        $inStream = $targetEntry.Open()
        try {
            $outStream = [System.IO.File]::Create($extractedBinary)
            try {
                $inStream.CopyTo($outStream)
            }
            finally {
                $outStream.Dispose()
            }
        }
        finally {
            $inStream.Dispose()
        }
    }
    finally {
        $zip.Dispose()
    }

    if (-not (Test-IsRegularNonSymlinkFile -Path $extractedBinary)) {
        throw "Extracted rg.exe is missing, empty, or a symlink."
    }

    $versionOutput = Get-RipgrepVersionLine -BinaryPath $extractedBinary
    if ($null -eq $versionOutput) {
        throw "Extracted rg.exe failed self-check (expected --version starting with 'ripgrep $RIPGREP_VERSION')."
    }

    $binaryHash = Get-FileSha256Hex -Path $extractedBinary
    $newStamp = "$RIPGREP_VERSION $RIPGREP_SHA256 $binaryHash"

    New-Item -ItemType Directory -Force -Path $vendorDir | Out-Null
    $stagedBinary = Join-Path $vendorDir (".rg.exe.tmp." + $runId)
    $stagedVersion = Join-Path $vendorDir (".version.tmp." + $runId)

    Copy-Item -LiteralPath $extractedBinary -Destination $stagedBinary -Force
    Set-Content -LiteralPath $stagedVersion -Value $newStamp -Encoding ASCII -NoNewline

    Move-AtomicFile -SourcePath $stagedBinary -DestinationPath $targetBinary
    $stagedBinary = $null
    Move-AtomicFile -SourcePath $stagedVersion -DestinationPath $versionFile
    $stagedVersion = $null

    Write-Host "Verified bundled ripgrep: $versionOutput"
}
finally {
    foreach ($p in @($downloadDir, $extractDir, $stagedBinary, $stagedVersion)) {
        if ($p -and (Test-Path -LiteralPath $p)) {
            Remove-Item -LiteralPath $p -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}
