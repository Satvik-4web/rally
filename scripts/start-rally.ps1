# RALLY 3.0 Unified Launcher
$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$RootDir = Split-Path -Parent $ScriptDir
$OrchDir = Join-Path $RootDir "services\orchestrator"
$PyExe = Join-Path $OrchDir ".venv\Scripts\python.exe"

Write-Host "=================================================" -ForegroundColor Cyan
Write-Host "  RALLY 3.0 — Universal Local Windows Voice Agent " -ForegroundColor Green
Write-Host "=================================================" -ForegroundColor Cyan

Set-Location $RootDir
& $PyExe (Join-Path $ScriptDir "run_daemon.py")
