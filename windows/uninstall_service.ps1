[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

$ServiceName = "BotAssistantBot"
$WindowsDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$WinSWExe = Join-Path $WindowsDir "BotAssistantService.exe"

function Invoke-NativeCommand {
    param(
        [string]$FilePath,
        [string[]]$Arguments = @(),
        [string]$ErrorMessage = "Command failed.",
        [switch]$IgnoreExitCode
    )
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $FilePath @Arguments
        $code = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
    if (-not $IgnoreExitCode -and $code -ne 0) {
        throw "$ErrorMessage (exit code: $code)"
    }
}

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
    Invoke-NativeCommand -FilePath $WinSWExe -Arguments @("stop") -IgnoreExitCode
    Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    Write-Host "Uninstalling service '$ServiceName'..."
    Invoke-NativeCommand -FilePath $WinSWExe -Arguments @("uninstall") -ErrorMessage "Failed to uninstall service."
}
else {
    Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    Invoke-NativeCommand -FilePath "sc.exe" -Arguments @("delete", $ServiceName) -ErrorMessage "Failed to delete service."
}

Write-Host "Service '$ServiceName' has been uninstalled." -ForegroundColor Green
