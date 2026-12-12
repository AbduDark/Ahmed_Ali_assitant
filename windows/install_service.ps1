[CmdletBinding()]
param(
    [ValidateSet("bot", "full")]
    [string]$Mode = "bot",

    [string]$PythonExe = "",

    [switch]$SkipDownload,

    [switch]$ForceReindex
)

$ErrorActionPreference = "Stop"

$ServiceName = "BotAssistantBot"
$WinSWUrl = "https://github.com/winsw/winsw/releases/download/v2.12.0/WinSW-x64.exe"

$WindowsDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $WindowsDir
$BackendDir = Join-Path $ProjectRoot "backend"
$VenvDir = Join-Path $BackendDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$LogDir = Join-Path $ProjectRoot "logs"
$WinSWExe = Join-Path $WindowsDir "BotAssistantService.exe"
$TemplatePath = Join-Path $WindowsDir "BotAssistantService.xml.template"
$XmlPath = Join-Path $WindowsDir "BotAssistantService.xml"

function Assert-Administrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        Write-Error "Please run PowerShell as Administrator (Run as Administrator) to install a Windows Service."
        exit 1
    }
}

function Test-PythonCandidate {
    param(
        [string]$ExePath,
        [string[]]$PrefixArgs = @()
    )
    if (-not $ExePath -or -not (Test-Path $ExePath)) {
        return "invalid"
    }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $probeCode = "import sys; print('ok' if (sys.version_info >= (3, 12) and sys.maxsize > 2**32) else ('too_old' if sys.version_info < (3, 12) else '32bit'))"
        $argsList = @($PrefixArgs) + @("-c", $probeCode)
        $out = & $ExePath @argsList 2>$null
        if ($LASTEXITCODE -ne 0) {
            return "invalid"
        }
        $status = ([string]$out).Trim()
        if ($status -in @("ok", "32bit", "too_old")) {
            return $status
        }
        return "invalid"
    }
    catch {
        return "invalid"
    }
    finally {
        $ErrorActionPreference = $prevEap
    }
}

function Resolve-PythonCommand {
    param([string]$RequestedPython)

    if ($RequestedPython) {
        if (-not (Test-Path $RequestedPython)) {
            throw "Specified Python executable not found: $RequestedPython"
        }
        $reqStatus = Test-PythonCandidate -ExePath $RequestedPython
        if ($reqStatus -eq "32bit") {
            throw "32-bit Python is not supported ($RequestedPython). PyMuPDF and tiktoken require 64-bit Python 3.12+ (amd64)."
        }
        if ($reqStatus -eq "too_old") {
            throw "Python 3.12 or newer (64-bit) is required. Found older version at: $RequestedPython"
        }
        if ($reqStatus -ne "ok") {
            throw "Specified Python executable is not valid: $RequestedPython"
        }
        return @{ Exe = [string]$RequestedPython; Args = @() }
    }

    $found32BitPath = $null

    foreach ($cmd in @(Get-Command "py.exe" -All -ErrorAction SilentlyContinue)) {
        $src = [string]$cmd.Source
        if ((Test-PythonCandidate -ExePath $src -PrefixArgs @("-3")) -eq "ok") {
            return @{ Exe = $src; Args = @("-3") }
        }
    }

    $candidates = New-Object System.Collections.Generic.List[string]

    foreach ($cmd in @(Get-Command "python.exe" -All -ErrorAction SilentlyContinue)) {
        $src = [string]$cmd.Source
        if ($src -and ($src -notmatch "WindowsApps")) {
            $candidates.Add($src)
        }
    }

    foreach ($regRoot in @("HKLM:\Software\Python\PythonCore", "HKCU:\Software\Python\PythonCore")) {
        if (Test-Path $regRoot) {
            $verKeys = Get-ChildItem -Path $regRoot -ErrorAction SilentlyContinue | Sort-Object Name -Descending
            foreach ($vk in $verKeys) {
                $instKey = Join-Path $vk.PSPath "InstallPath"
                if (Test-Path $instKey) {
                    $props = Get-ItemProperty -Path $instKey -ErrorAction SilentlyContinue
                    if ($props.ExecutablePath) {
                        $candidates.Add([string]$props.ExecutablePath)
                    }
                    elseif ($props.'(default)') {
                        $candidates.Add((Join-Path ([string]$props.'(default)') "python.exe"))
                    }
                }
            }
        }
    }

    $scanRoots = @(
        "C:\Program Files",
        "C:\",
        (Join-Path $env:LOCALAPPDATA "Programs\Python")
    )
    foreach ($root in $scanRoots) {
        if (Test-Path $root) {
            $pyDirs = Get-ChildItem -Path $root -Directory -Filter "Python*" -ErrorAction SilentlyContinue | Sort-Object Name -Descending
            foreach ($dir in $pyDirs) {
                $candidates.Add((Join-Path $dir.FullName "python.exe"))
            }
        }
    }

    $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($candidate in $candidates) {
        if (-not $candidate -or -not $seen.Add($candidate)) {
            continue
        }
        $status = Test-PythonCandidate -ExePath $candidate
        if ($status -eq "ok") {
            return @{ Exe = [string]$candidate; Args = @() }
        }
        if ($status -eq "32bit" -and -not $found32BitPath) {
            $found32BitPath = $candidate
        }
    }

    if ($found32BitPath) {
        throw "Only 32-bit Python was found ($found32BitPath). PyMuPDF and tiktoken require 64-bit Python 3.12+ (amd64). Install Python 3.12+ 64-bit and re-run."
    }

    throw "64-bit Python 3.12+ was not found on PATH or standard directories. Install Python 3.12+ (64-bit) or pass -PythonExe 'C:\Path\To\python.exe'."
}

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

function Escape-XmlValue {
    param([string]$Value)
    return [System.Security.SecurityElement]::Escape($Value)
}

Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  BotAssistant - Windows BackgroundService Installer (v4)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host ""

Assert-Administrator

# 1. Check .env
$EnvPath = Join-Path $ProjectRoot ".env"
$EnvExamplePath = Join-Path $ProjectRoot ".env.example"
if (-not (Test-Path $EnvPath)) {
    if (Test-Path $EnvExamplePath) {
        Copy-Item $EnvExamplePath $EnvPath
        Write-Host "[WARN] .env was missing - copied .env.example to .env." -ForegroundColor Yellow
        Write-Host "       Make sure TELEGRAM_BOT_TOKEN and your AI API key are set in .env before relying on the bot." -ForegroundColor Yellow
    }
    else {
        throw ".env file not found in $ProjectRoot"
    }
}

# 2. Check PDFs
foreach ($pdfName in @("EgyptianHistory-Ar-EB-part1.pdf", "EgyptianHistory-Ar-EB-part2.pdf")) {
    $pdfPath = Join-Path $ProjectRoot $pdfName
    if (-not (Test-Path $pdfPath)) {
        Write-Warning "Primary curriculum PDF not found: $pdfPath"
    }
    else {
        Write-Host "[OK] Found primary PDF: $pdfName" -ForegroundColor Green
    }
}

# 3. Create / verify Python virtual environment
if (-not (Test-Path $VenvPython)) {
    Write-Host "[1/6] Creating Python virtual environment in $VenvDir ..."
    $pyInfo = Resolve-PythonCommand -RequestedPython $PythonExe
    [string]$exe = $pyInfo.Exe
    [string[]]$prefixArgs = @($pyInfo.Args)
    Write-Host "       Using Python: $exe"

    $checkArgs = @($prefixArgs) + @("-c", "import sys; print(sys.version.split()[0]); sys.exit(0 if sys.version_info >= (3, 12) else 1)")
    Invoke-NativeCommand -FilePath $exe -Arguments $checkArgs -ErrorMessage "Python 3.12 or newer is required."

    $venvArgs = @($prefixArgs) + @("-m", "venv", $VenvDir)
    Invoke-NativeCommand -FilePath $exe -Arguments $venvArgs -ErrorMessage "Failed to create virtual environment."
}
else {
    Write-Host "[1/6] Using existing virtual environment: $VenvDir"
}

# 4. Install backend dependencies
Write-Host "[2/6] Installing Python dependencies..."
Invoke-NativeCommand -FilePath $VenvPython -Arguments @("-m", "pip", "install", "--upgrade", "pip", "setuptools", "wheel") -ErrorMessage "pip upgrade failed."
Invoke-NativeCommand -FilePath $VenvPython -Arguments @("-m", "pip", "install", "-e", $BackendDir) -ErrorMessage "Failed to install backend package."

# 5. Pre-build primary book index
Write-Host "[3/6] Indexing primary curriculum PDFs..."
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
Push-Location $BackendDir
try {
    $indexArgs = @("-m", "app.cli", "build-book-index")
    if ($ForceReindex) {
        $indexArgs += "--rebuild"
    }
    Invoke-NativeCommand -FilePath $VenvPython -Arguments $indexArgs -ErrorMessage "Book index build failed."
}
finally {
    Pop-Location
}

# 6. Ensure WinSW binary exists
Write-Host "[4/6] Preparing Windows Service Wrapper (WinSW)..."
if (-not (Test-Path $WinSWExe)) {
    if ($SkipDownload) {
        throw "WinSW executable not found at $WinSWExe and -SkipDownload was specified. Download WinSW-x64.exe v2.12.0 manually and rename it to $WinSWExe."
    }
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Write-Host "       Downloading WinSW v2.12.0 from GitHub..."
    Invoke-WebRequest -Uri $WinSWUrl -OutFile $WinSWExe -UseBasicParsing
}
Write-Host "[OK] WinSW binary ready: $WinSWExe" -ForegroundColor Green

# 7. Render WinSW XML configuration
Write-Host "[5/6] Generating service configuration ($XmlPath)..."
if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}

$Arguments = "-m app.bot_service"
if ($Mode -eq "full") {
    $Arguments = "-m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1"
}

$templateContent = Get-Content -Path $TemplatePath -Raw -Encoding UTF8
$renderedXml = $templateContent.Replace("{{PYTHON_EXE}}", (Escape-XmlValue $VenvPython))
$renderedXml = $renderedXml.Replace("{{ARGUMENTS}}", (Escape-XmlValue $Arguments))
$renderedXml = $renderedXml.Replace("{{WORKING_DIR}}", (Escape-XmlValue $BackendDir))
$renderedXml = $renderedXml.Replace("{{LOG_DIR}}", (Escape-XmlValue $LogDir))
[System.IO.File]::WriteAllText($XmlPath, $renderedXml, (New-Object System.Text.UTF8Encoding($false)))

# 8. Install and start Windows Service
Write-Host "[6/6] Registering and starting Windows Service '$ServiceName'..."
$existingService = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($existingService) {
    if ($existingService.Status -ne "Stopped") {
        Write-Host "       Stopping existing service..."
        Invoke-NativeCommand -FilePath $WinSWExe -Arguments @("stop") -IgnoreExitCode
        Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
    }
    Invoke-NativeCommand -FilePath $WinSWExe -Arguments @("uninstall") -IgnoreExitCode
    Start-Sleep -Seconds 2
}

Invoke-NativeCommand -FilePath $WinSWExe -Arguments @("install") -ErrorMessage "WinSW service installation failed."

Invoke-NativeCommand -FilePath "sc.exe" -Arguments @("failure", $ServiceName, "reset=", "86400", "actions=", "restart/10000/restart/30000/restart/60000") -IgnoreExitCode

Invoke-NativeCommand -FilePath $WinSWExe -Arguments @("start") -ErrorMessage "Failed to start service $ServiceName. Check logs in $LogDir."

Start-Sleep -Seconds 2
$svc = Get-Service -Name $ServiceName
Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Service installed and started successfully!" -ForegroundColor Green
Write-Host "  Service Name: $ServiceName ($($svc.Status))" -ForegroundColor Green
Write-Host "  Mode:         $Mode ($Arguments)" -ForegroundColor Green
Write-Host "  Logs:         $LogDir" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host ""
