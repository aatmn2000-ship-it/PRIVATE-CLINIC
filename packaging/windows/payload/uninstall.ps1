# -------------------------------------------------------------------------
# Shifa Clinic Suite - uninstall step (Windows PowerShell 5.1).
#
# Removes the program, shortcuts and the per-user "Apps" registry entry.
# PATIENT DATA IS KEPT by default: the database, key vault and backups in
# C:\ProgramData\Shifa Clinic are only deleted if the user explicitly
# confirms it at the prompt.
# -------------------------------------------------------------------------

param(
    [Parameter(Mandatory = $false)]
    [string]$InstallRoot = (Split-Path -Parent $PSScriptRoot)
)

$ErrorActionPreference = 'Stop'
$AppName = 'Shifa Clinic Suite'
$DataDir = 'C:\ProgramData\Shifa Clinic'

$shell = New-Object -ComObject WScript.Shell
$answer = $shell.Popup(
    ("Remove Shifa Clinic Suite from this computer?`n`n" +
     "Patient records, the key vault and backups in:`n" +
     $DataDir + "`n`n" +
     "will be KEPT unless you explicitly choose to delete them.`n`n" +
     "\u06A9\u06CC\u0627 \u0627\u0650\u0646\u0633\u0679\u0627\u0644 \u06C1\u0679\u0627\u0646\u0627 \u06C1\u06D2\u061F"),
    0, $AppName, 4 + 48)
if ($answer -ne 6) { exit 0 }

try {
    # Shortcuts
    $startMenuDir = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Shifa Clinic Suite'
    if (Test-Path -LiteralPath $startMenuDir) {
        Remove-Item -LiteralPath $startMenuDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    $desktop = [Environment]::GetFolderPath('Desktop')
    Remove-Item -LiteralPath (Join-Path $desktop 'Shifa Clinic Suite.lnk') -Force -ErrorAction SilentlyContinue

    # Registry entry
    Remove-Item -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\Shifa Clinic Suite' `
                -Recurse -Force -ErrorAction SilentlyContinue

    # Firewall rules (best effort)
    try {
        netsh advfirewall firewall delete rule name='Shifa Clinic Suite' | Out-Null
    } catch {}

    # Ask about patient data only if it actually exists
    if (Test-Path -LiteralPath $DataDir) {
        $del = $shell.Popup(
            ("Delete patient data as well?`n`n" + $DataDir + "`n`n" +
             "ALL patient records, keys and backups will be permanently deleted.`n`n" +
             "کیا مریضوں کا ریکارڈ بھی مٹا دیا جائے؟"),
            0, $AppName, 4 + 48)
        if ($del -eq 6) {
            Remove-Item -LiteralPath $DataDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
} catch {
    $shell.Popup(('Uninstall problem: ' + $_.Exception.Message), 0, $AppName, 0 + 16) | Out-Null
}

# Delete the install folder from outside itself (it cannot delete its own
# running script's directory reliably), after a short grace period.
$parent = Split-Path -Parent $InstallRoot
$leaf   = Split-Path -Leaf   $InstallRoot
$late = ('/c ping -n 3 127.0.0.1 > nul & rd /s /q "' + (Join-Path $parent $leaf) + '"')
Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\cmd.exe') `
              -ArgumentList $late -WindowStyle Hidden

$shell.Popup('Shifa Clinic Suite has been removed.', 0, $AppName, 0 + 64) | Out-Null
exit 0
