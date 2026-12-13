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

# Refuse a constant Inno Setup does not define (j-0406, d-0260). ISCC accepts an unknown
# one and the installer dies when it runs - 'internal error: Unknown constant "userprofile"'
# is how the uninstaller stopped before it could ask its own question. So this runs before
# the compile, and the compile is not the check.
$script:ConstantsGuard = Join-Path $script:InstallerDir 'inno_constants.py'
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host ''
    Write-Host 'Cannot check the installer sources: python is not on PATH.' -ForegroundColor Red
    Write-Host '  What failed: the constant guard (scripts/installer/inno_constants.py) could not run.'
    Write-Host '  Why: python runs the guard, and this shell cannot find it.'
    Write-Host '  Fix: install Python, or run the guard yourself: python scripts\installer\inno_constants.py'
    exit 2
}
& python $script:ConstantsGuard
if ($LASTEXITCODE -ne 0) {
    Write-Host ''
    Write-Host 'The installer did not build: it uses a constant Inno Setup does not define.' -ForegroundColor Red
    Write-Host '  What failed: the line the guard named above.'
    Write-Host '  Why: Inno compiles an unknown constant and fails when the installer runs, so a buyer would meet it.'
    Write-Host '  Fix: use the Inno name ({userpf} is the user profile folder, {%USERPROFILE} the variable).'
    exit 2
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

# Build from a staging directory, not from wherever the repository happens to be checked
# out: Inno Setup embeds a value derived from the source path, so the same commit in two
# directories produced two different installers (t-1669: three checkouts, three hashes, same
# size). The staging path is fixed in shape and unique per process, so two builds can run at
# the same time without seeing each other (d-0214), and it is removed when the compile ends,
# success or failure.
$staging = Join-Path $env:TEMP ("tancat-installer-build-" + $PID)
$script:StagingDir = $staging
try {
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
    # Normalise the timestamps too: Inno Setup embeds each source file's time, so two
    # checkouts made at different moments built different bytes even with identical content.
    Get-ChildItem -LiteralPath $staging | ForEach-Object {
        $_.LastWriteTimeUtc = [datetime]::new(2000, 1, 1, 0, 0, 0, [DateTimeKind]::Utc)
    }
    $stagedIss = Join-Path $staging (Split-Path -Leaf $script:IssPath)

    Write-Host ''
    Write-Host "Building TanCat $Version"
    Write-Host "  Compiler: $($iscc.Path)  ($($iscc.Where))"
    Write-Host "  Staging:  $staging"
    # Compile into this run's own output folder, then publish the finished file into
    # $OutputDir. Two builds at once cannot both write one output path - Inno reports
    # "The output file appears to be in use" - and since both produce identical bytes, the
    # last copy wins and nothing is lost (d-0214).
    $stagedOut = Join-Path $staging 'out'
    New-Item -ItemType Directory -Force -Path $stagedOut | Out-Null
    & $iscc.Path "/DAppVersion=$Version" "/O$stagedOut" $stagedIss
    if ($LASTEXITCODE -ne 0) {
        Write-Host ''
        Write-Host 'The installer did not build.' -ForegroundColor Red
        Write-Host "  What failed: Inno Setup returned $LASTEXITCODE."
        Write-Host '  Why: the compiler printed the reason above, usually a missing file next to tancat.iss.'
        Write-Host '  Fix: read the last compiler message, correct it, and run this script again.'
        exit 1
    }

    $builtSetup = Join-Path $stagedOut 'TanCat-Setup.exe'
    if (-not (Test-Path -LiteralPath $builtSetup)) {
        Write-Host "The compiler reported success but produced no setup program in $builtSetup" -ForegroundColor Red
        exit 1
    }

    $hash = (Get-FileHash -LiteralPath $builtSetup -Algorithm SHA256).Hash
    $bytes = (Get-Item -LiteralPath $builtSetup).Length
    $setup = Join-Path $OutputDir 'TanCat-Setup.exe'
    $published = $false
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        try {
            Copy-Item -LiteralPath $builtSetup -Destination $setup -Force
            $published = $true
            break
        } catch {
            if ($attempt -eq 19) {
                Write-Host "The setup program was built but could not be copied to $setup" -ForegroundColor Red
                Write-Host "  What failed: $($_.Exception.Message)"
                Write-Host '  Why: another process is holding the file, usually a second build in the same folder.'
                Write-Host '  Fix: wait for it to finish, or pass -OutputDir with a folder of its own.'
                exit 1
            }
            Start-Sleep -Milliseconds 250
        }
    }
    if (-not $published) { exit 1 }
}
catch {
    Write-Host ''
    Write-Host 'The installer did not build.' -ForegroundColor Red
    Write-Host "  What failed: staging the payloads failed: $($_.Exception.Message)"
    Write-Host '  Why: the temporary folder could not be written, usually a locked file or a full disk.'
    Write-Host '  Fix: close anything holding the file, then run this script again.'
    exit 1
}
finally {
    if (Test-Path -LiteralPath $staging) {
        Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
    }
}

$size = [math]::Round($bytes / 1MB, 1)

# The hash is read from the built file and written beside it, and the install pages take it
# from the same place by script (below), so no value is ever copied by hand (t-1669, t-1688).
# The payloads are pinned to CRLF in .gitattributes and their timestamps are fixed in staging,
# so the same commit builds the same bytes on any checkout.
$hashFile = Join-Path $OutputDir 'TanCat-Setup.sha256'
Set-Content -LiteralPath $hashFile -Value "$hash  TanCat-Setup.exe" -Encoding ASCII

# The pages that offer the file take their fingerprint from this build, not from a person:
# the writer hashes the artefact, rewrites the marked blocks and records artifact.json, which
# is what the CI test compares a committed page against (t-1688).
$writer = Join-Path $script:InstallerDir 'write_fingerprint.py'
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { $python = Get-Command py -ErrorAction SilentlyContinue }
if ($python -and (Test-Path -LiteralPath $writer)) {
    & $python.Source $writer --setup $setup
    if ($LASTEXITCODE -ne 0) {
        Write-Host 'Warning: the install pages were not updated with this build''s fingerprint.' -ForegroundColor Yellow
        Write-Host "  Fix: python $writer --setup $setup"
    }
} else {
    Write-Host 'Warning: python was not found, so the install pages were not updated.' -ForegroundColor Yellow
    Write-Host "  Fix: python $writer --setup $setup"
}

Write-Host ''
Write-Host 'Installer built.'
Write-Host "  Path:    $setup"
Write-Host "  Bytes:   $bytes ($size MB)"
Write-Host "  Version: $Version"
Write-Host "  SHA-256: $hash"
Write-Host "  Hash file: $hashFile"
Write-Host ''
Write-Host 'Release asset name: TanCat-Setup.exe   (no version in the name - the page links'
Write-Host '                   https://github.com/tancat-ai/tancat/releases/latest/download/TanCat-Setup.exe,'
Write-Host '                   so the name must stay fixed or that address stops resolving)'
Write-Host "Release to attach it to: the release for v$Version (create or update it by hand;"
Write-Host '                   nothing in this repository uploads anything.)'
Write-Host ''
Write-Host 'Next, in this order:'
Write-Host '  1. Upload the file to that release under the name TanCat-Setup.exe.'
Write-Host '  2. Run: python scripts/installer/write_fingerprint.py --from-release'
Write-Host '     That hashes the file the download address serves - not this build - and writes'
Write-Host '     the fingerprint into both pages and scripts/installer/artifact.json.'
Write-Host '  3. Commit those three files, then regenerate the PDF:'
Write-Host '     python scripts/maintenance/make_landing_assets.py'
Write-Host 'Skipping step 2 leaves the page showing the previous upload while this build sits'
Write-Host 'unpublished; --check fails when the build is newer than the recorded upload.'
Write-Host ''
Write-Host 'Nothing here is code-signed: an EV certificate does not skip SmartScreen, so the'
Write-Host 'page carries the fingerprint and the "More info, then Run anyway" path until'
Write-Host 'reputation exists.'
exit 0
