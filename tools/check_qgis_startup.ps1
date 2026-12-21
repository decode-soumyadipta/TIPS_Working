<#
.SYNOPSIS
    Starts the real QGIS several times and reports whether TIPS loads without crashing it.

.DESCRIPTION
    Some start-up crashes only occur inside a real QGIS (its own application style, main window and
    Qt build), never in stand-alone tests. This script is the check that matters before and after
    installing TIPS on a machine: it launches QGIS, waits for the plugin to load, closes QGIS, and
    repeats.

    It also resets QGIS's "plugin crashed" flags first. After any crash QGIS disables the plugin and
    shows "This plugin is disabled because it previously crashed QGIS" until those flags are cleared.

    Close QGIS yourself before running this. It refuses to run while QGIS is open, so no work is lost.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File "%APPDATA%\QGIS\QGIS3\profiles\default\python\plugins\TIPS\tools\check_qgis_startup.ps1"

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File check_qgis_startup.ps1 -Runs 5 -QgisBat "C:\Program Files\QGIS 3.22.16\bin\qgis-ltr.bat"
#>
param(
    [int]$Runs = 3,
    [string]$QgisBat = "",
    [string]$Profile = "$env:APPDATA\QGIS\QGIS3\profiles\default"
)

if (-not $QgisBat) {
    $found = Get-ChildItem "C:\Program Files\QGIS*\bin\qgis*.bat" -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -notmatch "grass|designer|process|bin-g7" } | Sort-Object FullName -Descending | Select-Object -First 1
    if (-not $found) { Write-Host "QGIS launcher not found. Pass it with -QgisBat." -ForegroundColor Red; exit 2 }
    $QgisBat = $found.FullName
}
$ini = Join-Path $Profile "QGIS\QGIS3.ini"
if (-not (Test-Path $ini)) { Write-Host "QGIS settings not found at $ini. Start QGIS once first." -ForegroundColor Red; exit 2 }
if (Get-Process -Name "qgis*-bin*" -ErrorAction SilentlyContinue) {
    Write-Host "QGIS is running. Close it first (this check starts and stops QGIS itself)." -ForegroundColor Red; exit 2
}

Write-Host "QGIS launcher : $QgisBat"
Write-Host "Profile       : $Profile`n"
$ok = 0
for ($i = 1; $i -le $Runs; $i++) {
    # Make sure TIPS is enabled and not flagged as crashed.
    $lines = Get-Content $ini | Where-Object { $_ -notmatch '^watchDog[\\/]TIPS=' }
    $lines = $lines | ForEach-Object { if ($_ -match '^TIPS=false$') { 'TIPS=true' } else { $_ } }
    if (-not ($lines -match '^TIPS=true$')) {
        $at = [array]::IndexOf($lines, '[PythonPlugins]')
        if ($at -ge 0) { $lines = $lines[0..$at] + 'TIPS=true' + $lines[($at + 1)..($lines.Count - 1)] }
    }
    Set-Content $ini -Value $lines -Encoding utf8

    $null = Start-Process cmd.exe -ArgumentList "/c", "`"$QgisBat`"" -WindowStyle Minimized
    $verdict = "no result in 60 s"; $stableSince = $null
    for ($t = 0; $t -lt 60; $t++) {
        Start-Sleep -Seconds 1
        if (Get-Process -Name qgiscrashhandler -ErrorAction SilentlyContinue) { $verdict = "CRASHED"; break }
        $q = Get-Process | Where-Object { $_.Name -like "qgis*-bin*" } | Select-Object -First 1
        $flagged = Select-String $ini -Pattern '^watchDog[\\/]TIPS=' -Quiet
        if ($q -and -not $flagged -and $t -gt 6) {
            if ($null -eq $stableSince) { $stableSince = $t } elseif ($t - $stableSince -ge 5) { $verdict = "loaded"; break }
        }
    }
    if ($verdict -eq "loaded") { $ok++ }
    Write-Host ("Launch {0}/{1}: {2}" -f $i, $Runs, $verdict)
    Get-Process | Where-Object { $_.Name -like "qgis*" } | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
}
# leave the profile in a clean state either way
$lines = Get-Content $ini | Where-Object { $_ -notmatch '^watchDog[\\/]TIPS=' }
Set-Content $ini -Value $lines -Encoding utf8

if ($ok -eq $Runs) { Write-Host "`nPASS: TIPS loaded in all $Runs launches." -ForegroundColor Green; exit 0 }
Write-Host "`nFAIL: TIPS loaded in $ok of $Runs launches. Send the QGIS version and this output." -ForegroundColor Red
exit 1
