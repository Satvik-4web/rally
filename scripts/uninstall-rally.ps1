# RALLY 3.0 Clean Uninstaller
param(
    [switch]$PurgeUserData = $false
)

$ErrorActionPreference = "SilentlyContinue"
$RootDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Definition)

Write-Host "=== Uninstalling RALLY 3.0 ===" -ForegroundColor Yellow

# Remove shortcuts
$DesktopLnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "RALLY 3.0.lnk"
$StartupLnk = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup\RALLY 3.0.lnk"
if (Test-Path $DesktopLnk) { Remove-Item $DesktopLnk -Force; Write-Host "Removed Desktop shortcut" }
if (Test-Path $StartupLnk) { Remove-Item $StartupLnk -Force; Write-Host "Removed Startup shortcut" }

# Remove legacy HKCU Run keys if present from RALLY 2.0
Remove-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name "RALLY2_Assistant"
Remove-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name "RALLY2_AlwaysOn"

if ($PurgeUserData) {
    $DataDir = Join-Path $RootDir "services\orchestrator\data"
    if (Test-Path $DataDir) {
        Remove-Item $DataDir -Recurse -Force
        Write-Host "Purged local data directory: $DataDir" -ForegroundColor Red
    }
}

Write-Host "=== RALLY 3.0 Uninstalled Cleanly ===" -ForegroundColor Green
