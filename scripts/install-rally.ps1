# RALLY 3.0 User-Space Installer (No VBScript, No Hidden Registry Persistence)
param(
    [switch]$CreateDesktopShortcut = $true,
    [switch]$CreateStartupShortcut = $false
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Definition)
$OrchDir = Join-Path $RootDir "services\orchestrator"
$DesktopDir = Join-Path $RootDir "apps\desktop"

Write-Host "=== Installing RALLY 3.0 ===" -ForegroundColor Cyan

# 1. Setup Python virtual environment
if (-not (Test-Path (Join-Path $OrchDir ".venv\Scripts\python.exe"))) {
    Write-Host "Creating Python virtual environment..."
    python -m venv (Join-Path $OrchDir ".venv")
}
$PyExe = Join-Path $OrchDir ".venv\Scripts\python.exe"
$PipExe = Join-Path $OrchDir ".venv\Scripts\pip.exe"

Write-Host "Installing Python dependencies..."
& $PipExe install -e "$OrchDir[dev]"

# 2. Build Desktop App
Write-Host "Installing Node packages & building RALLY 3.0 Desktop UI..."
Set-Location $DesktopDir
npm install
npm run build

# 3. Create Shortcuts via WScript.Shell
$WshShell = New-Object -ComObject WScript.Shell
$PywExe = Join-Path $OrchDir ".venv\Scripts\pythonw.exe"
$DaemonScript = Join-Path $RootDir "scripts\run_daemon.py"

if ($CreateDesktopShortcut) {
    $DesktopLnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "RALLY 3.0.lnk"
    $sc = $WshShell.CreateShortcut($DesktopLnk)
    $sc.TargetPath = $PywExe
    $sc.Arguments = "`"$DaemonScript`""
    $sc.WorkingDirectory = $RootDir
    $sc.Description = "RALLY 3.0 Universal Voice Assistant"
    $sc.Save()
    Write-Host "[OK] Created Desktop shortcut: $DesktopLnk" -ForegroundColor Green
}

if ($CreateStartupShortcut) {
    $StartupLnk = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs\Startup\RALLY 3.0.lnk"
    $sc2 = $WshShell.CreateShortcut($StartupLnk)
    $sc2.TargetPath = $PywExe
    $sc2.Arguments = "`"$DaemonScript`""
    $sc2.WorkingDirectory = $RootDir
    $sc2.Description = "RALLY 3.0 (User-Approved Startup)"
    $sc2.Save()
    Write-Host "[OK] Created Startup shortcut: $StartupLnk" -ForegroundColor Green
}

Write-Host "=== RALLY 3.0 Installation Complete ===" -ForegroundColor Green
