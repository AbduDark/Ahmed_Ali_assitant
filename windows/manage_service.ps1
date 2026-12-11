[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet("status", "start", "stop", "restart", "logs", "reindex")]
    [string]$Action = "status",

    [int]$Lines = 80
)

$ErrorActionPreference = "Stop"

$ServiceName = "BotAssistantBot"
$WindowsDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $WindowsDir
$BackendDir = Join-Path $ProjectRoot "backend"
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
$LogDir = Join-Path $ProjectRoot "logs"
$WinSWExe = Join-Path $WindowsDir "BotAssistantService.exe"

switch ($Action) {
    "status" {
        $svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
        if (-not $svc) {
            Write-Host "Service '$ServiceName' is NOT installed." -ForegroundColor Yellow
            exit 1
        }
        $svc | Select-Object Name, DisplayName, Status, StartType | Format-Table -AutoSize
    }
    "start" {
        if (Test-Path $WinSWExe) {
            & $WinSWExe start
        }
        else {
            Start-Service -Name $ServiceName
        }
        Get-Service -Name $ServiceName | Select-Object Name, Status | Format-Table -AutoSize
    }
    "stop" {
        if (Test-Path $WinSWExe) {
            & $WinSWExe stop
        }
        else {
            Stop-Service -Name $ServiceName -Force
        }
        Get-Service -Name $ServiceName | Select-Object Name, Status | Format-Table -AutoSize
    }
    "restart" {
        if (Test-Path $WinSWExe) {
            & $WinSWExe restart
        }
        else {
            Restart-Service -Name $ServiceName -Force
        }
        Get-Service -Name $ServiceName | Select-Object Name, Status | Format-Table -AutoSize
    }
    "logs" {
        $botLog = Join-Path $LogDir "bot.log"
        $wrapperLog = Join-Path $LogDir "BotAssistantService.out.log"
        $errLog = Join-Path $LogDir "BotAssistantService.err.log"

        if (Test-Path $botLog) {
            Write-Host "--- $botLog (last $Lines lines) ---" -ForegroundColor Cyan
            Get-Content -Path $botLog -Tail $Lines -Encoding UTF8
        }
        elseif (Test-Path $wrapperLog) {
            Write-Host "--- $wrapperLog (last $Lines lines) ---" -ForegroundColor Cyan
            Get-Content -Path $wrapperLog -Tail $Lines -Encoding UTF8
        }
        else {
            Write-Host "No log files found yet in $LogDir" -ForegroundColor Yellow
        }

        if (Test-Path $errLog) {
            $errContent = Get-Content -Path $errLog -Tail 30 -Encoding UTF8
            if ($errContent) {
                Write-Host "`n--- $errLog (last 30 lines) ---" -ForegroundColor Red
                $errContent
            }
        }
    }
    "reindex" {
        if (-not (Test-Path $VenvPython)) {
            throw "Virtual environment Python not found: $VenvPython"
        }
        $env:PYTHONUTF8 = "1"
        $env:PYTHONIOENCODING = "utf-8"
        Push-Location $BackendDir
        try {
            & $VenvPython -m app.cli build-book-index --rebuild
        }
        finally {
            Pop-Location
        }
        $svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
        if ($svc -and $svc.Status -eq "Running") {
            Write-Host "Restarting service to load the updated index..."
            if (Test-Path $WinSWExe) {
                & $WinSWExe restart
            }
            else {
                Restart-Service -Name $ServiceName -Force
            }
        }
    }
}
