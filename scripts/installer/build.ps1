<#
.SYNOPSIS
    Build TanCat-Setup.exe and print its path and SHA-256.

.DESCRIPTION
    Compiles scripts/installer/tancat.iss with Inno Setup 6 and reports the hash of the
    file that was produced. The hash is what the download page publishes: with no code
    signing certificate, it is the only check a careful buyer can make.

    Inno Setup is not installed by this script. If it is missing, the script says what to
    install and stops - installing a compiler on someone's machine is their decision.

.PARAMETER Version
    Version string written into the installer. Default: read from pyproject.toml.

.PARAMETER OutputDir
    Where the setup file lands. Default: the repository's dist\ folder.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\installer\build.ps1
#>
#Requires -Version 5.1
[CmdletBinding()]
param(
    [string]$Version = '',
    [string]$OutputDir = ''
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$script:InstallerDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$script:RepoRoot = Split-Path -Parent (Split-Path -Parent $script:InstallerDir)
$script:IssPath = Join-Path $script:InstallerDir 'tancat.iss'

function Find-Iscc {
    <# Returns @{ Path; Where } so the output says which install was used.

       Order matters: the per-user install is where Inno Setup puts itself when it is
       installed without administrator rights, and it is not on PATH - so it is checked
       first, then the machine-wide locations, then PATH. #>
    foreach ($candidate in @(
            @{ Path = (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'); Where = 'per-user install' },
            @{ Path = (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'); Where = 'Program Files (x86)' },
            @{ Path = (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'); Where = 'Program Files' }
        )) {
        if ($candidate.Path -and (Test-Path -LiteralPath $candidate.Path)) {
            return [pscustomobject]@{ Path = $candidate.Path; Where = $candidate.Where }
        }
    }
    $command = Get-Command iscc -ErrorAction SilentlyContinue
    if ($command) { return [pscustomobject]@{ Path = $command.Source; Where = 'PATH' } }
    return $null
}

function Get-ProjectVersion {
    $pyproject = Join-Path $script:RepoRoot 'pyproject.toml'
    if (Test-Path -LiteralPath $pyproject) {
        $match = Select-String -LiteralPath $pyproject -Pattern '^version\s*=\s*"([^"]+)"' | Select-Object -First 1
        if ($match) { return $match.Matches[0].Groups[1].Value }
    }
    return '0.1.2'
}

if (-not $Version) { $Version = Get-ProjectVersion }
if (-not $OutputDir) { $OutputDir = Join-Path $script:RepoRoot 'dist' }
if (-not (Test-Path -LiteralPath $OutputDir)) {
    New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
}

$iscc = Find-Iscc
if (-not $iscc) {
    Write-Host ''
    Write-Host 'Inno Setup 6 is not installed, so TanCat-Setup.exe cannot be built here.' -ForegroundColor Yellow
    Write-Host '  What to install: Inno Setup 6, from https://jrsoftware.org/isdl.php'
    Write-Host '  Or, with winget:  winget install --id JRSoftware.InnoSetup'
    Write-Host '  Then run this script again. Nothing was changed on this machine.'
    exit 2
}

# Build from a fixed staging directory, not from wherever the repository happens to be
# checked out: Inno Setup embeds a value derived from the source path, so the same commit in
# two directories produced two different installers (t-1669: three checkouts, three hashes,
# same size). Staging makes the compiled paths identical on every machine.
$staging = Join-Path $env:TEMP 'tancat-installer-build'
if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force }
New-Item -ItemType Directory -Force -Path $staging | Out-Null
Copy-Item -LiteralPath $script:IssPath -Destination $staging
foreach ($payload in @('bootstrap.ps1', 'TanCat.cmd')) {
    $from = Join-Path $script:InstallerDir $payload
    if (-not (Test-Path -LiteralPath $from)) {
        throw "The installer payload is missing: $from"
    }
    Copy-Item -LiteralPath $from -Destination $staging
}
# Normalise the timestamps too: Inno Setup embeds each source file's time, so two checkouts
# made at different moments built different bytes even with identical content (t-1669).
Get-ChildItem -LiteralPath $staging | ForEach-Object {
    $_.LastWriteTimeUtc = [datetime]::new(2000, 1, 1, 0, 0, 0, [DateTimeKind]::Utc)
}
$stagedIss = Join-Path $staging (Split-Path -Leaf $script:IssPath)

Write-Host ''
Write-Host "Building TanCat $Version"
Write-Host "  Compiler: $($iscc.Path)  ($($iscc.Where))"
Write-Host "  Staging:  $staging"
& $iscc.Path "/DAppVersion=$Version" "/O$OutputDir" $stagedIss
if ($LASTEXITCODE -ne 0) {
    Write-Host ''
    Write-Host 'The installer did not build.' -ForegroundColor Red
    Write-Host "  What failed: Inno Setup returned $LASTEXITCODE."
    Write-Host '  Why: the compiler printed the reason above, usually a missing file next to tancat.iss.'
    Write-Host '  Fix: read the last compiler message, correct it, and run this script again.'
    exit 1
}

$setup = Join-Path $OutputDir 'TanCat-Setup.exe'
if (-not (Test-Path -LiteralPath $setup)) {
    Write-Host "The compiler reported success but there is no $setup" -ForegroundColor Red
    exit 1
}

$hash = (Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash
$bytes = (Get-Item -LiteralPath $setup).Length
$size = [math]::Round($bytes / 1MB, 1)

# The hash is read from the built file and written beside it, so nothing downstream has to
# retype it: the release step uploads this file and pastes this value, and the page carries
# whatever the release step publishes (t-1669). The payloads are pinned to CRLF in
# .gitattributes, so the same commit builds the same bytes on any checkout.
$hashFile = Join-Path $OutputDir 'TanCat-Setup.sha256'
Set-Content -LiteralPath $hashFile -Value "$hash  TanCat-Setup.exe" -Encoding ASCII

Write-Host ''
Write-Host 'Installer built.'
Write-Host "  Path:    $setup"
Write-Host "  Bytes:   $bytes ($size MB)"
Write-Host "  Version: $Version"
Write-Host "  SHA-256: $hash"
Write-Host "  Hash file: $hashFile"
Write-Host ''
Write-Host "Release asset name: TanCat-Setup-$Version.exe"
Write-Host "Release download URL: https://github.com/tancat-ai/tancat/releases/download/v$Version/TanCat-Setup-$Version.exe"
Write-Host 'Attach the file to that release; do not commit it (dist/ is gitignored). Then paste'
Write-Host 'the SHA-256 above beside the download and on the install page - take it from this'
Write-Host 'output or from the .sha256 file, never from memory.'
Write-Host ''
Write-Host 'Nothing here is code-signed: an EV certificate does not skip SmartScreen, so the'
Write-Host 'download page carries the hash and the "More info, then Run anyway" path until'
Write-Host 'reputation exists.'
exit 0
