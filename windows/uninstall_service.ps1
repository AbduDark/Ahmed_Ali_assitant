[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

$ServiceName = "BotAssistantBot"
$WindowsDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$WinSWExe = Join-Path $WindowsDir "BotAssistantService.exe"

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Error "Please run PowerShell as Administrator to uninstall the Windows Service."
    exit 1
}

$svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if (-not $svc) {
    Write-Host "Service '$ServiceName' is not installed." -ForegroundColor Yellow
    exit 0
}

Write-Host "Stopping service '$ServiceName'..."
if (Test-Path $WinSWExe) {
    try {
        & $WinSWExe stop | Out-Null
    }
    catch {
        Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Seconds 2
    Write-Host "Uninstalling service '$ServiceName'..."
    & $WinSWExe uninstall
}
else {
    Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    & sc.exe delete $ServiceName
}

Write-Host "Service '$ServiceName' has been uninstalled." -ForegroundColor Green
