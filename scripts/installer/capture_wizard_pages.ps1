<#
.SYNOPSIS
    Walk a built TanCat installer's wizard and record each page's title and text for a human to read.

.DESCRIPTION
    Installs nothing by itself - it runs a setup program you name - and it is NOT for an
    unattended run. Run it only in a scheduled window the owner has agreed to, on a machine
    where installing TanCat is allowed (a throwaway Windows VM or sandbox). Never run it
    while he is using the machine: it opens windows on the desktop and clicks through them.
    It also leaves the product installed if you let the wizard finish - close it with Cancel
    at the page you are checking if you do not want that.

    It reads every visible page of the wizard through Windows UI Automation: the page title
    (the wizard's window title) and the text controls shown on the page. It presses the
    Next / Install / Finish button to move on, and Cancel to stop, and writes one plain text
    file for a person to read: a heading per page, then each line of text on that page.

    It changes nothing in the repository and does not need it. The output goes beside the
    setup file unless -OutFile says otherwise.

.PARAMETER SetupPath
    The built installer to walk, e.g. dist\TanCat-Setup.exe.

.PARAMETER OutFile
    Where to write the page dump (default: <SetupPath name>.wizard.txt beside the setup).

.PARAMETER MaxPages
    Safety stop: stop after this many pages have been recorded (default 12).

.PARAMETER TimeoutSeconds
    How long to wait for the wizard window to appear (default 30).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\installer\capture_wizard_pages.ps1 -SetupPath dist\TanCat-Setup.exe
#>
param(
    [Parameter(Mandatory = $true)][string]$SetupPath,
    [string]$OutFile = '',
    [int]$MaxPages = 12,
    [int]$TimeoutSeconds = 30
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

if (-not (Test-Path -LiteralPath $SetupPath)) {
    Write-Error "No setup file at $SetupPath"
    exit 2
}
$setup = (Resolve-Path -LiteralPath $SetupPath).Path
if (-not $OutFile) { $OutFile = "$setup.wizard.txt" }

$lines = New-Object System.Collections.Generic.List[string]
$lines.Add("# Wizard pages of $([System.IO.Path]::GetFileName($setup))")
$lines.Add("# read $(Get-Date -Format s) through Windows UI Automation")
$lines.Add('')

$proc = Start-Process -FilePath $setup -ArgumentList @('/NORESTART') -PassThru

$wizard = $null
$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
while ((Get-Date) -lt $deadline -and $null -eq $wizard) {
    Start-Sleep -Milliseconds 500
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $proc.Id)
    $wizard = [System.Windows.Automation.AutomationElement]::RootElement.FindFirst(
        [System.Windows.Automation.TreeScope]::Children, $cond)
}
if ($null -eq $wizard) {
    Write-Output 'No wizard window appeared; nothing recorded.'
    exit 1
}

function Get-PageLines([System.Windows.Automation.AutomationElement]$Page) {
    $out = New-Object System.Collections.Generic.List[string]
    $all = $Page.FindAll([System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.Condition]::TrueCondition)
    foreach ($e in $all) {
        $name = $e.Current.Name
        $type = $e.Current.ControlType.ProgrammaticName
        if ($name -and $type -match 'Text|CheckBox|RadioButton|Button|Heading') {
            $out.Add(('[{0}] {1}' -f ($type -replace 'ControlType\.', ''), $name))
        }
    }
    return $out
}

function Find-Button([System.Windows.Automation.AutomationElement]$Page, [string[]]$Titles) {
    foreach ($e in $Page.FindAll([System.Windows.Automation.TreeScope]::Descendants,
            [System.Windows.Automation.Condition]::TrueCondition)) {
        if ($e.Current.ControlType.ProgrammaticName -ne 'ControlType.Button') { continue }
        foreach ($t in $Titles) {
            if ($e.Current.Name -like $t) { return $e }
        }
    }
    return $null
}

$seen = @{}
for ($page = 0; $page -lt $MaxPages; $page++) {
    Start-Sleep -Milliseconds 800
    $title = $wizard.Current.Name
    $body = (Get-PageLines -Page $wizard) -join "`n"
    $key = "$title|$body"
    if (-not $seen.ContainsKey($key)) {
        $seen[$key] = $true
        $lines.Add("## Page $($page + 1): $title")
        $lines.Add('')
        $lines.Add($body)
        $lines.Add('')
    }

    if ($null -ne (Find-Button -Page $wizard -Titles @('Cancel'))) {
        $finish = Find-Button -Page $wizard -Titles @('Finish', '&Finish')
        if ($null -ne $finish) { break }
        $next = Find-Button -Page $wizard -Titles @('Next >', '&Next >', 'Install', '&Install')
        if ($null -eq $next) { break }
        $invoke = $next.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
        $invoke.Invoke()
        continue
    }
    break
}

$lines.Add('# stopped at page ' + $page + '; the wizard was left open or closed by its own last button')

$still = Get-Process -Id $proc.Id -ErrorAction SilentlyContinue
if ($null -ne $still -and $null -ne $wizard) {
    $cancel = Find-Button -Page $wizard -Titles @('Cancel')
    if ($null -ne $cancel) {
        try {
            $cancel.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
        } catch { }
    }
}

Set-Content -LiteralPath $OutFile -Value ($lines -join "`n") -Encoding UTF8
Write-Output "Wrote $OutFile"
