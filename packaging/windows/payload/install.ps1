# -------------------------------------------------------------------------
# Shifa Clinic Suite - post-extract installer step (Windows PowerShell 5.1).
#
# The setup stub has already extracted the payload into -InstallRoot.
# This script:
#   1. creates Start Menu + Desktop shortcuts,
#   2. registers the app in "Settings > Apps" (per-user uninstall entry),
#   3. best-effort adds Windows Defender Firewall rules for the LAN
#      features (TCP 8770 / UDP 8771) when running elevated,
#   4. offers to launch the application.
#
# Compatible with Windows PowerShell 5.1 on a stock Windows 10/11 laptop.
# ASCII-only file on purpose; the .cmd caller must not misread it.
# -------------------------------------------------------------------------

param(
    [Parameter(Mandatory = $false)]
    [string]$InstallRoot = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = 'Stop'
$Version = '@@VERSION@@'
$AppName = 'Shifa Clinic Suite'
$LogFile = Join-Path $env:TEMP 'ShifaInstall.log'
$Lines = New-Object System.Collections.Generic.List[string]

function Write-Log([string]$Message) {
    $Lines.Add((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + '  ' + $Message)
}

function Get-EstimatedSizeKb([string]$Root) {
    try {
        $sum = (Get-ChildItem -LiteralPath $Root -Recurse -File -ErrorAction SilentlyContinue |
                Measure-Object -Property Length -Sum).Sum
        if ($null -eq $sum) { return 1 }
        return [Math]::Max(1, [int]($sum / 1KB))
    } catch { return 1 }
}

try {
    Write-Log ("Install start - root=" + $InstallRoot + " version=" + $Version)

    $exe = Join-Path $InstallRoot 'ShifaClinicSuite.exe'
    $icon = Join-Path $InstallRoot 'shifa.ico'
    if (-not (Test-Path -LiteralPath $exe)) {
        throw ("Launcher not found: " + $exe)
    }

    # ---- 1. Shortcuts ----------------------------------------------------
    $shell = New-Object -ComObject WScript.Shell

    $startMenuDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Shifa Clinic Suite'
    New-Item -ItemType Directory -Force -Path $startMenuDir | Out-Null

    $lnk = $shell.CreateShortcut((Join-Path $startMenuDir 'Shifa Clinic Suite.lnk'))
    $lnk.TargetPath = $exe
    $lnk.WorkingDirectory = $InstallRoot
    $lnk.IconLocation = $icon + ',0'
    $lnk.Description = ($AppName + ' ' + $Version)
    $lnk.Save()
    Write-Log 'Start Menu shortcut created'

    $unlnk = $shell.CreateShortcut((Join-Path $startMenuDir 'Uninstall Shifa Clinic Suite.lnk'))
    $unlnk.TargetPath = Join-Path $env:SystemRoot 'System32\cmd.exe'
    $unlnk.Arguments = ('/c "' + (Join-Path $InstallRoot '_setup\uninstall.cmd') + '" "' + $InstallRoot + '"')
    $unlnk.WorkingDirectory = $InstallRoot
    $unlnk.IconLocation = (Join-Path $env:SystemRoot 'System32\shell32.dll') + ',32'
    $unlnk.Description = 'Remove Shifa Clinic Suite'
    $unlnk.Save()
    Write-Log 'Uninstall shortcut created'

    $desktop = [Environment]::GetFolderPath('Desktop')
    $dlnk = $shell.CreateShortcut((Join-Path $desktop 'Shifa Clinic Suite.lnk'))
    $dlnk.TargetPath = $exe
    $dlnk.WorkingDirectory = $InstallRoot
    $dlnk.IconLocation = $icon + ',0'
    $dlnk.Description = ($AppName + ' ' + $Version)
    $dlnk.Save()
    Write-Log 'Desktop shortcut created'

    # ---- 2. Per-user "Apps & features" entry ------------------------------
    $uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Shifa Clinic Suite'
    New-Item -Path $uninstallKey -Force | Out-Null
    $cmdUninstall = ('"' + (Join-Path $env:SystemRoot 'System32\cmd.exe') + '" /c "' +
                     (Join-Path $InstallRoot '_setup\uninstall.cmd') + '" "' + $InstallRoot + '"')
    Set-ItemProperty -Path $uninstallKey -Name 'DisplayName'     -Value ($AppName + ' ' + $Version)
    Set-ItemProperty -Path $uninstallKey -Name 'DisplayVersion'  -Value $Version
    Set-ItemProperty -Path $uninstallKey -Name 'DisplayIcon'     -Value ($icon + ',0')
    Set-ItemProperty -Path $uninstallKey -Name 'Publisher'       -Value 'Shifa Clinic'
    Set-ItemProperty -Path $uninstallKey -Name 'InstallLocation' -Value $InstallRoot
    Set-ItemProperty -Path $uninstallKey -Name 'UninstallString' -Value $cmdUninstall
    Set-ItemProperty -Path $uninstallKey -Name 'NoModify'        -Value 1 -Type DWord
    Set-ItemProperty -Path $uninstallKey -Name 'NoRepair'        -Value 1 -Type DWord
    Set-ItemProperty -Path $uninstallKey -Name 'EstimatedSize'   -Value (Get-EstimatedSizeKb $InstallRoot) -Type DWord
    Write-Log 'Registry uninstall entry written'

    # ---- 3. Firewall rules (best effort; needs admin) ----------------------
    # The app itself works fine without them: Windows shows its own
    # "allow access" prompt the first time the LAN server starts.
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
               ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($isAdmin) {
        try {
            $pythonw = Join-Path $InstallRoot 'runtime\pythonw.exe'
            netsh advfirewall firewall delete rule name='Shifa Clinic Suite' | Out-Null
            netsh advfirewall firewall add rule name='Shifa Clinic Suite' dir=in action=allow program="$pythonw" enable=yes | Out-Null
            netsh advfirewall firewall add rule name='Shifa Clinic Suite' dir=out action=allow program="$pythonw" enable=yes | Out-Null
            Write-Log 'Firewall rules added'
        } catch {
            Write-Log ('Firewall rules skipped: ' + $_.Exception.Message)
        }
    } else {
        Write-Log 'Not elevated - firewall rules left to the Windows first-run prompt'
    }

    Write-Log 'Install completed successfully'
    $success = $true
} catch {
    Write-Log ('ERROR: ' + $_.Exception.Message)
    $success = $false
} finally {
    try { [IO.File]::WriteAllLines($LogFile, $Lines) } catch {}
}

if ($success) {
    $wsh = New-Object -ComObject WScript.Shell
    $answer = $wsh.Popup(
        ("Shifa Clinic Suite was installed successfully.`n`n" +
         "You will find it in the Start Menu and on the Desktop.`n`n" +
         "\u062A\u0646\u0635\u06CC\u0628 \u06A9\u0627\u0645\u0644 \u06C1\u0648 \u06AF\u06CC\u0627\u06D4`n`n" +
         "Launch it now?"),
        0, ($AppName + ' ' + $Version), 4 + 64)
    if ($answer -eq 6) {
        Start-Process -FilePath (Join-Path $InstallRoot 'ShifaClinicSuite.exe')
    }
    exit 0
} else {
    $wsh = New-Object -ComObject WScript.Shell
    $wsh.Popup(
        ("Installation failed. A log was saved to:`n" + $LogFile),
        0, $AppName, 0 + 16) | Out-Null
    exit 1
}
