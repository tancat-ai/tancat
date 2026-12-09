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

Write-Host ''
Write-Host "Building TanCat $Version"
Write-Host "  Compiler: $($iscc.Path)  ($($iscc.Where))"
& $iscc.Path "/DAppVersion=$Version" "/O$OutputDir" $script:IssPath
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
$size = [math]::Round((Get-Item -LiteralPath $setup).Length / 1MB, 1)

Write-Host ''
Write-Host 'Installer built.'
Write-Host "  Path:    $setup"
Write-Host "  Size:    $size MB"
Write-Host "  Version: $Version"
Write-Host "  SHA-256: $hash"
Write-Host ''
Write-Host 'Publish the SHA-256 beside the download. Nothing here is code-signed: an EV'
Write-Host 'certificate does not skip SmartScreen, so the download page carries the hash and'
Write-Host 'the "More info, then Run anyway" path until reputation exists.'
exit 0
