<#
.SYNOPSIS
    TanCat setup for a Windows buyer: one script, no prompts, safe to run twice.

.DESCRIPTION
    The path a non-developer takes after double-clicking TanCat-Setup.exe, and the same
    path anyone can run from a PowerShell window:

        1. find uv, and install it from its official script if it is missing
        2. uv tool install --python 3.14 "tancat[pdf,ocr]" (or upgrade it when it is already there)
        3. tancat install-browser   (Chromium, once)
        4. tancat ui --port N       and open the browser at that port

    Every failure prints one sentence on what failed, one on why, and the exact fix. The
    stack trace goes to a log file under %LOCALAPPDATA%\TanCat\logs. Nothing is prompted
    for, nothing is sent anywhere, and no user data is touched: generated tests, evidence,
    the licence and downloaded model files are never deleted by this script.

.PARAMETER Port
    First port to try for the app. Default 8501. If it is taken by something else, the
    next free port is used and named.

.PARAMETER NoBrowser
    Start the app but do not open a browser window (used by the proof run and by CI).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File bootstrap.ps1
#>
#Requires -Version 5.1
[CmdletBinding()]
param(
    [int]$Port = 8501,
    [switch]$NoBrowser,
    # What uv installs. The published package by default; a local wheel when testing a
    # build that is not on the index yet. The extras add the PDF reader and CPU OCR.
    [string]$PackageSpec = 'tancat'
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$script:LogDir = Join-Path $env:LOCALAPPDATA 'TanCat\logs'
$script:LogFile = Join-Path $script:LogDir ('setup-{0:yyyyMMdd-HHmmss}.log' -f (Get-Date))
# A local wheel or sdist needs the package name in front of the path
# ("tancat[pdf,ocr] @ path"); the published package does not. Both forms carry
# the [pdf,ocr] extras so PDF upload and scanned-page OCR work after setup. One
# rule, used by install and upgrade.
if ($PackageSpec -match '\.(whl|tar\.gz)$') {
    $script:InstallSpec = "tancat[pdf,ocr] @ $PackageSpec"
} else {
    $script:InstallSpec = "tancat[pdf,ocr]"
}
# The tool environment is pinned to Python 3.14: faiss-cpu has no cp315 Windows
# wheel, and uv can otherwise reuse an existing uv-managed Python 3.15 on a
# machine where an earlier setup attempt downloaded it. One value is used by
# install, upgrade and every by-hand Fix string. By-hand forms:
#   uv tool install --python 3.14 "tancat[pdf,ocr]"
#   uv tool upgrade --python 3.14 "tancat[pdf,ocr]"
$script:ToolPython = '3.14'

$script:MaxPortTries = 20
$script:StartupSeconds = 90

function Write-Log {
    param([string]$Message)
    try {
        if (-not (Test-Path -LiteralPath $script:LogDir)) {
            New-Item -ItemType Directory -Force -Path $script:LogDir | Out-Null
        }
        $stamp = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
        Add-Content -LiteralPath $script:LogFile -Value "[$stamp] $Message" -Encoding UTF8
    } catch {
        # A log that cannot be written must never be the reason setup fails.
    }
}

function Write-Step {
    param([string]$Message)
    Write-Host "  $Message"
    Write-Log "STEP  $Message"
}

function Stop-WithHelp {
    param(
        [string]$What,
        [string]$Why,
        [string]$Fix
    )
    Write-Log "FAILED: $What | $Why | $Fix"
    Write-Host ''
    Write-Host 'TanCat setup could not finish.' -ForegroundColor Red
    Write-Host "  What failed: $What"
    Write-Host "  Why:         $Why"
    Write-Host "  Fix:         $Fix"
    Write-Host "  The details are in: $script:LogFile"
    exit 1
}

function Invoke-Logged {
    <# Run a native command, append everything it prints to the log, return its exit code. #>
    param(
        [string]$FilePath,
        [string[]]$Arguments,
        [string]$What,
        [string]$Why,
        [string]$Fix
    )
    Write-Log "RUN   $FilePath $($Arguments -join ' ')"
    # Native tools write progress to stderr; with ErrorActionPreference=Stop, PowerShell
    # turns that into a terminating NativeCommandError. Here stderr is data for the log,
    # not an exception, so the preference is relaxed for the call and restored after.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $FilePath @Arguments 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
    foreach ($line in $output) {
        Write-Log "  | $line"
    }
    if ($code -ne 0) {
        Stop-WithHelp -What $What -Why $Why -Fix $Fix
    }
    return $output
}

function Get-UvResolutionReason {
    <# The real uv explanation for a resolution failure, never a network guess. #>
    param([string[]]$Output)
    $interesting = @(
        $Output | ForEach-Object { "$_" } | Where-Object {
            $_ -match 'No solution found|cause:|Because |has no wheels|no wheels with|we can conclude|hint:'
        }
    )
    if ($interesting.Count -eq 0) {
        $interesting = @($Output | ForEach-Object { "$_" } | Where-Object { $_.Trim() } | Select-Object -First 4)
    }
    return (($interesting | Select-Object -First 4) -join ' ')
}

function Get-UvInstallFailure {
    <# Classify a failed uv tool install so the buyer gets the real cause. #>
    param(
        [string[]]$Output,
        [string]$Uv
    )
    $joined = ($Output -join "`n")
    if ($joined -match 'No solution found|no wheels with a matching platform tag|no wheels with a matching|has no wheels') {
        return [pscustomobject]@{
            What = 'TanCat could not be installed for this Python version.'
            Why = "uv reported: $(Get-UvResolutionReason -Output $Output)"
            Fix = "Install Python 3.14 and run setup again, or send this log to hello@tancat.dev. Run this by hand to see the full reason: $Uv tool install --python $script:ToolPython $script:InstallSpec"
        }
    }
    if ($joined -match 'Build failures|running build_ext|swig\.exe|Microsoft Visual C\+\+') {
        return [pscustomobject]@{
            What = 'TanCat could not be installed: one of its dependencies had to be compiled here.'
            Why = 'A package had no ready-made build for this Python, so uv tried to compile it and this machine has no C++ build tools.'
            Fix = 'Install Microsoft C++ Build Tools (the "Desktop development with C++" workload), then run setup again. If that is not something you can do, write to hello@tancat.dev and we will send a build that needs no compiler.'
        }
    }
    return [pscustomobject]@{
        What = 'TanCat could not be installed.'
        Why = 'uv could not download the packages, which is usually a proxy, a firewall or no internet.'
        Fix = "Run this by hand to see the reason: $Uv tool install --python $script:ToolPython $script:InstallSpec"
    }
}

function Find-Uv {
    $command = Get-Command uv -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    $candidate = Join-Path $env:USERPROFILE '.local\bin\uv.exe'
    if (Test-Path -LiteralPath $candidate) { return $candidate }
    return $null
}

function Install-Uv {
    <# The official installer, the same one uv's own documentation gives. #>
    Write-Step 'Installing uv (the package manager TanCat uses), from its official script...'
    Write-Log 'RUN   irm https://astral.sh/uv/install.ps1 | iex (via a child PowerShell)'
    $child = & powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex" 2>&1
    $code = $LASTEXITCODE
    foreach ($line in $child) { Write-Log "  | $line" }
    if ($code -ne 0) {
        Stop-WithHelp -What 'uv could not be installed.' `
            -Why 'The download from astral.sh failed, which is usually a proxy or a blocked connection.' `
            -Fix 'Run this script again with internet access, or install uv by hand from https://docs.astral.sh/uv/getting-started/installation/ and run it again.'
    }
    $uvBin = Join-Path $env:USERPROFILE '.local\bin'
    if ((Test-Path -LiteralPath $uvBin) -and ($env:Path -notlike "*$uvBin*")) {
        $env:Path = "$uvBin;$env:Path"
    }
    $found = Find-Uv
    if (-not $found) {
        Stop-WithHelp -What 'uv installed, but this window cannot see it.' `
            -Why 'uv puts itself in %USERPROFILE%\.local\bin and a new window is needed to pick it up.' `
            -Fix 'Close this window, open a new PowerShell window, and run TanCat Setup again.'
    }
    return $found
}

function Get-ToolState {
    <# Is the tancat tool installed for this user? uv owns the answer. #>
    param([string]$Uv)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $listed = & $Uv tool list 2>&1
    } finally {
        $ErrorActionPreference = $previous
    }
    $script:BrokenTool = $false
    foreach ($line in $listed) {
        Write-Log "  | $line"
        if ($line -match '^\s*tancat\s+v?(\d+\.\d+\.\d+)') {
            return $Matches[1]
        }
        # An interrupted install leaves an environment uv cannot use, and uv then refuses
        # every later install with "Invalid environment". Detect it here so setup can
        # repair it instead of reporting a dead end.
        if ($line -match 'Ignoring malformed tool .?tancat' -or $line -match 'Invalid environment') {
            $script:BrokenTool = $true
        }
    }
    return $null
}

function Test-TanCatServer {
    <# Is the address a TanCat/Streamlit app, and not something else? #>
    param([int]$CandidatePort)
    try {
        $response = Invoke-WebRequest -Uri "http://localhost:$CandidatePort/" -UseBasicParsing -TimeoutSec 3
        $body = [string]$response.Content
        if ($response.StatusCode -eq 200 -and $body -match 'Streamlit|TanCat') {
            return $true
        }
    } catch {
        Write-Log "  | port $CandidatePort did not answer: $($_.Exception.Message)"
    }
    return $false
}

function Test-PortFree {
    param([int]$CandidatePort)
    try {
        $listener = [System.Net.Sockets.TcpClient]::new()
        $listener.Connect('127.0.0.1', $CandidatePort)
        $listener.Close()
        return $false
    } catch {
        return $true
    }
}

function Resolve-Port {
    <# Ours and answering: reuse it. Someone else's: take the next free one. #>
    param([int]$FirstPort)
    for ($candidate = $FirstPort; $candidate -lt ($FirstPort + $script:MaxPortTries); $candidate++) {
        if (Test-PortFree -CandidatePort $candidate) {
            return [pscustomobject]@{ Port = $candidate; AlreadyRunning = $false }
        }
        if (Test-TanCatServer -CandidatePort $candidate) {
            return [pscustomobject]@{ Port = $candidate; AlreadyRunning = $true }
        }
        Write-Step "Port $candidate is in use by something else. Trying $($candidate + 1)."
    }
    Stop-WithHelp -What "No free port between $FirstPort and $($FirstPort + $script:MaxPortTries - 1)." `
        -Why 'Every candidate port is occupied by another program.' `
        -Fix "Close something that is using those ports, or run: tancat ui --port 9000"
}

function Open-TanCat {
    param([int]$TargetPort)
    if ($NoBrowser) {
        Write-Step "TanCat is serving at http://localhost:$TargetPort (no browser opened, as asked)."
        return
    }
    try {
        Start-Process -FilePath "http://localhost:$TargetPort"
        Write-Step "Opened http://localhost:$TargetPort in your browser."
    } catch {
        Write-Log "  | could not open a browser: $($_.Exception.Message)"
        Write-Step "TanCat is serving at http://localhost:$TargetPort - open that address in your browser."
    }
}

function Wait-ForServer {
    param([int]$TargetPort)
    $deadline = (Get-Date).AddSeconds($script:StartupSeconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-TanCatServer -CandidatePort $TargetPort) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

# ---------------------------------------------------------------------------
# The three steps a buyer sees
# ---------------------------------------------------------------------------

Write-Host ''
Write-Host 'TanCat setup' -ForegroundColor Cyan
Write-Log '--- setup started ---'
Write-Log "user=$env:USERNAME computer=$env:COMPUTERNAME powershell=$($PSVersionTable.PSVersion)"

# 1. uv
$uv = Find-Uv
if ($uv) {
    Write-Step "uv is already here: $uv"
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $uvVersion = & $uv --version 2>&1
    } finally {
        $ErrorActionPreference = $previous
    }
    Write-Log "uv version: $uvVersion"
} else {
    $uv = Install-Uv
    Write-Step "uv is ready: $uv"
}

# 2. the tool
$installedVersion = Get-ToolState -Uv $uv
if ($installedVersion) {
    Write-Step "TanCat $installedVersion is already installed. Checking for a newer version..."
    # A local wheel needs the name in front of the path ("package @ path"); the published
    # package does not. A failed upgrade is not fatal: the installed copy still works, so
    # the buyer is told and setup carries on rather than stopping at the door.
    $previousUpgrade = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $upgrade = & $uv tool upgrade --python $script:ToolPython $script:InstallSpec 2>&1
        $upgradeCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousUpgrade
    }
    foreach ($line in $upgrade) { Write-Log "  | $line" }
    if ($upgradeCode -ne 0) {
        Write-Step 'Could not check for a newer TanCat. The installed one still works.'
        Write-Log "upgrade exit $upgradeCode; continuing"
    } else {
        $upToDate = ($upgrade -join ' ') -match 'Nothing to upgrade|already up-to-date|already up to date'
        if ($upToDate) {
            Write-Step 'TanCat is up to date. Nothing to install.'
        } else {
            Write-Step 'TanCat updated.'
        }
    }
} else {
    if ($script:BrokenTool) {
        Write-Step 'A previous install of TanCat did not finish. Repairing it (your files are not touched)...'
        Invoke-Logged -FilePath $uv -Arguments @('tool', 'uninstall', 'tancat') `
            -What 'The unfinished TanCat install could not be cleared.' `
            -Why 'uv keeps a half-written environment and could not remove it.' `
            -Fix "Delete this folder and run setup again: $env:APPDATA\uv\tools\tancat" | Out-Null
    }
    Write-Step 'Installing TanCat...'
    $previousInstall = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $installOutput = & $uv tool install --python $script:ToolPython $script:InstallSpec 2>&1
        $installCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previousInstall
    }
    foreach ($line in $installOutput) { Write-Log "  | $line" }
    if ($installCode -ne 0) {
        $failure = Get-UvInstallFailure -Output $installOutput -Uv $uv
        Stop-WithHelp -What $failure.What -Why $failure.Why -Fix $failure.Fix
    }
    $installedVersion = Get-ToolState -Uv $uv
    if (-not $installedVersion) {
        Stop-WithHelp -What 'TanCat installed but uv does not list it.' `
            -Why 'The tool directory uv writes to is not on this user account.' `
            -Fix "Run: $uv tool list   and send that output to hello@tancat.dev"
    }
    Write-Step "TanCat $installedVersion installed."
}

# The shim uv just installed, by its full path: another checkout's tancat on PATH must
# never be the thing this script starts or upgrades.
$toolBin = Join-Path $env:USERPROFILE '.local\bin'
$tancatPath = $null
$shim = Join-Path $toolBin 'tancat.exe'
if (Test-Path -LiteralPath $shim) {
    $tancatPath = $shim
    if ($env:Path -notlike "*$toolBin*") {
        $env:Path = "$toolBin;$env:Path"
    }
}
if (-not $tancatPath) {
    $command = Get-Command tancat -ErrorAction SilentlyContinue
    if ($command) { $tancatPath = $command.Source }
}
if (-not $tancatPath) {
    Stop-WithHelp -What 'TanCat installed, but the tancat command is not on PATH.' `
        -Why 'uv put the command in %USERPROFILE%\.local\bin and this window has not picked it up.' `
        -Fix 'Close this window, open a new PowerShell window, and run TanCat Setup again.'
}
Write-Log "tancat shim: $tancatPath"

# The commands this installer drives. A build without them cannot be finished by this
# script, and the buyer gets one sentence rather than a usage dump from argparse.
$previousEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
    $helpText = (& $tancatPath --help 2>&1) -join "`n"
} finally {
    $ErrorActionPreference = $previousEap
}
Write-Log "tancat --help:`n$helpText"
if (($helpText -notmatch 'install-browser') -or ($helpText -notmatch '\bui\b')) {
    Stop-WithHelp -What 'This TanCat build cannot start the app or fetch the browser.' `
        -Why "The installed version ($installedVersion) does not offer them yet; the app and browser commands arrive in the next release of TanCat." `
        -Fix "Write to hello@tancat.dev for the newer build, or run setup again after: uv tool upgrade --python $script:ToolPython 'tancat[pdf,ocr]'"
}

# 3. the browser it drives (Chromium only, by design)
Write-Step 'Checking the Chromium browser TanCat drives...'
Invoke-Logged -FilePath $tancatPath -Arguments @('install-browser') `
    -What 'The browser TanCat drives could not be installed.' `
    -Why 'The Chromium download was blocked, or there is not enough disk space for about 130 MB.' `
    -Fix 'Check your internet connection and free disk space, then run: tancat install-browser' | Out-Null
Write-Step 'Chromium is ready.'

# 4. start, or reuse what is already running
$resolved = Resolve-Port -FirstPort $Port
if ($resolved.AlreadyRunning) {
    Write-Step "TanCat is already running at http://localhost:$($resolved.Port). Nothing to install."
    Open-TanCat -TargetPort $resolved.Port
    Write-Log '--- setup finished (already running) ---'
    exit 0
}

if ($resolved.Port -ne $Port) {
    Write-Step "Port $Port was busy, so TanCat will use $($resolved.Port)."
}

$stdoutLog = Join-Path $script:LogDir 'app-out.log'
$stderrLog = Join-Path $script:LogDir 'app-err.log'
Write-Step "Starting TanCat on http://localhost:$($resolved.Port)..."
try {
    $appProcess = Start-Process -FilePath $tancatPath -ArgumentList @('ui', '--port', "$($resolved.Port)") `
        -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog -WindowStyle Hidden -PassThru
    # The installer and the uninstaller use this to stop only OUR process, never every
    # python.exe on the machine.
    try {
        $pidFile = Join-Path $env:LOCALAPPDATA 'TanCat\app.pid'
        Set-Content -LiteralPath $pidFile -Value $appProcess.Id -Encoding ASCII
        Write-Log "  | app pid $($appProcess.Id) written to $pidFile"
    } catch {
        Write-Log "  | could not write the pid file: $($_.Exception.Message)"
    }
} catch {
    Write-Log "  | Start-Process failed: $($_.Exception.Message)"
    Stop-WithHelp -What 'TanCat could not be started.' `
        -Why 'Windows refused to run the tancat command in the background.' `
        -Fix 'Run this in a PowerShell window to see the message: tancat ui'
}

if (-not (Wait-ForServer -TargetPort $resolved.Port)) {
    Stop-WithHelp -What 'TanCat started but did not answer in time.' `
        -Why "Nothing came back from http://localhost:$($resolved.Port) within $script:StartupSeconds seconds. A proxy, antivirus or a missing model server are the usual causes." `
        -Fix "Run: tancat ui --port $($resolved.Port)   in a PowerShell window, and read the message it prints. The app's own log is $stdoutLog"
}

Write-Step 'TanCat is ready.'
Open-TanCat -TargetPort $resolved.Port
Write-Log '--- setup finished ---'
exit 0
