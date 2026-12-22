<#
.SYNOPSIS
    TW-Stock-Radar Windows 工作排程器一鍵設定腳本（週一至週五盤後背景靜默自動執行）

.DESCRIPTION
    自動偵測已安裝的 Tauri 桌面版獨立引擎（免 Python），或本機 backend/.venv Python 環境，
    於 Windows 工作排程器建立「TW-Stock-Radar-Daily」任務（免系統管理員權限，不跳出黑框）。

.EXAMPLE
    # 建立週一至週五 16:35 自動盤後選股與模擬倉排程
    .\scripts\setup_windows_schedule.ps1 -Time "16:35"

.EXAMPLE
    # 查詢目前排程狀態
    .\scripts\setup_windows_schedule.ps1 -Status

.EXAMPLE
    # 移除排程
    .\scripts\setup_windows_schedule.ps1 -Remove
#>

param(
    [string]$Time = "16:35",
    [switch]$Status,
    [switch]$Remove
)

$ErrorActionPreference = "Stop"
$TaskName = "TW-Stock-Radar-Daily"

if ($Status) {
    schtasks.exe /Query /TN $TaskName /FO LIST 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[狀態] 尚未建立 Windows 排程 ($TaskName)" -ForegroundColor Yellow
    }
    exit 0
}

if ($Remove) {
    schtasks.exe /Delete /TN $TaskName /F 2>$null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "[完成] 已移除 Windows 排程：$TaskName" -ForegroundColor Green
    } else {
        Write-Host "[提示] 找不到排程 $TaskName（可能原本就未設定）" -ForegroundColor Yellow
    }
    exit 0
}

if ($Time -notmatch "^([01]\d|2[0-3]):[0-5]\d$") {
    Write-Error "時間格式錯誤：請使用 24 小時制 HH:MM（例如 16:35）"
}

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptDir
$AppDataRoot = Join-Path $env:APPDATA "dev.twstockradar.desktop"

# 1. 優先偵測已安裝的 Tauri 桌面版獨立引擎（免裝 Python）
$SidecarCandidates = @(
    (Join-Path $env:LOCALAPPDATA "TW-Stock-Radar\tw-stock-radar-engine.exe"),
    (Join-Path $env:ProgramFiles "TW-Stock-Radar\tw-stock-radar-engine.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "TW-Stock-Radar\tw-stock-radar-engine.exe")
)

$SidecarExe = $SidecarCandidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1

if ($SidecarExe) {
    $ConfigPath = Join-Path $AppDataRoot "config\config.yaml"
    $OutputDir = Join-Path $AppDataRoot "output"
    $ExecLine = "`"$SidecarExe`" --mode daily --config `"$ConfigPath`""
    Write-Host "[偵測] 使用已安裝的桌面版獨立引擎：$SidecarExe" -ForegroundColor Cyan
} else {
    $VenvPy = Join-Path $RepoRoot "backend\.venv\Scripts\python.exe"
    $MainPy = Join-Path $RepoRoot "backend\main.py"
    if (Test-Path $VenvPy) {
        $PyExe = $VenvPy
    } else {
        $PyExe = "python"
    }
    $ConfigPath = Join-Path $RepoRoot "backend\config.yaml"
    if (-not (Test-Path $ConfigPath)) {
        Copy-Item (Join-Path $RepoRoot "backend\config.example.yaml") $ConfigPath
    }
    $OutputDir = Join-Path $RepoRoot "output"
    $ExecLine = "`"$PyExe`" `"$MainPy`" --mode daily --config `"$ConfigPath`""
    Write-Host "[偵測] 使用本機 Python 環境：$PyExe" -ForegroundColor Cyan
}

New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$LogFile = Join-Path $OutputDir "scheduled_daily.log"
$CmdFile = Join-Path $OutputDir "run_daily_scheduled.cmd"
$VbsFile = Join-Path $OutputDir "run_daily_silent.vbs"
$TimeHint = Join-Path $OutputDir "schedule_time.txt"

$BatContent = @"
@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
echo [%DATE% %TIME%] === TW-Stock-Radar Scheduled Daily Run === >> "$LogFile"
$ExecLine >> "$LogFile" 2>&1
"@

$VbsContent = @"
Set sh = CreateObject("Wscript.Shell")
sh.Run """$CmdFile""", 0, False
"@

Set-Content -Path $CmdFile -Value $BatContent -Encoding Ascii
Set-Content -Path $VbsFile -Value $VbsContent -Encoding Ascii
Set-Content -Path $TimeHint -Value $Time -Encoding Ascii

$TaskRun = "wscript.exe //B `"$VbsFile`""
schtasks.exe /Create /SC WEEKLY /D MON,TUE,WED,THU,FRI /TN $TaskName /TR $TaskRun /ST $Time /F
if ($LASTEXITCODE -ne 0) {
    Write-Error "建立 Windows 工作排程失敗（exit=$LASTEXITCODE）"
}

Write-Host ""
Write-Host "[成功] 已建立 Windows 自動排程！" -ForegroundColor Green
Write-Host "  任務名稱：$TaskName"
Write-Host "  執行時間：每週一至週五 $Time（背景靜默執行，不跳黑框）"
Write-Host "  執行日誌：$LogFile"
