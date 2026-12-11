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
        return $false
    }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $argsList = @($PrefixArgs) + @("-c", "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)")
        $null = & $ExePath @argsList 2>$null
        return ($LASTEXITCODE -eq 0)
    }
    catch {
        return $false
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
        return @{ Exe = [string]$RequestedPython; Args = @() }
    }

    foreach ($cmd in @(Get-Command "py.exe" -All -ErrorAction SilentlyContinue)) {
        $src = [string]$cmd.Source
        if (Test-PythonCandidate -ExePath $src -PrefixArgs @("-3")) {
            return @{ Exe = $src; Args = @("-3") }
        }
    }

    foreach ($cmd in @(Get-Command "python.exe" -All -ErrorAction SilentlyContinue)) {
        $src = [string]$cmd.Source
        if ($src -and ($src -notmatch "WindowsApps")) {
            if (Test-PythonCandidate -ExePath $src) {
                return @{ Exe = $src; Args = @() }
            }
        }
    }

    $commonPaths = @(
        "C:\Python314\python.exe",
        "C:\Python313\python.exe",
        "C:\Python312\python.exe",
        "C:\Program Files\Python314\python.exe",
        "C:\Program Files\Python313\python.exe",
        "C:\Program Files\Python312\python.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python314\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe")
    )
    foreach ($candidate in $commonPaths) {
        if (Test-PythonCandidate -ExePath $candidate) {
            return @{ Exe = [string]$candidate; Args = @() }
        }
    }

    throw "Python 3.12+ was not found on PATH or standard directories. Install Python 3.12+ (with Add to PATH) or pass -PythonExe 'C:\Path\To\python.exe'."
}

function Escape-XmlValue {
    param([string]$Value)
    return [System.Security.SecurityElement]::Escape($Value)
}

Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  BotAssistant - Windows BackgroundService Installer (v2)" -ForegroundColor Cyan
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
    & $exe @checkArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Python 3.12 or newer is required."
    }

    $venvArgs = @($prefixArgs) + @("-m", "venv", $VenvDir)
    & $exe @venvArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to create virtual environment."
    }
}
else {
    Write-Host "[1/6] Using existing virtual environment: $VenvDir"
}

# 4. Install backend dependencies
Write-Host "[2/6] Installing Python dependencies..."
& $VenvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) {
    throw "pip upgrade failed."
}

& $VenvPython -m pip install -e $BackendDir
if ($LASTEXITCODE -ne 0) {
    throw "Failed to install backend package."
}

# 5. Pre-build primary book index
Write-Host "[3/6] Indexing primary curriculum PDFs..."
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
Push-Location $BackendDir
try {
    if ($ForceReindex) {
        & $VenvPython -m app.cli build-book-index --rebuild
    }
    else {
        & $VenvPython -m app.cli build-book-index
    }
    if ($LASTEXITCODE -ne 0) {
        throw "Book index build failed."
    }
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
        try {
            & $WinSWExe stop | Out-Null
        }
        catch {
            Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
        }
        Start-Sleep -Seconds 2
    }
    & $WinSWExe uninstall | Out-Null
    Start-Sleep -Seconds 2
}

& $WinSWExe install
if ($LASTEXITCODE -ne 0) {
    throw "WinSW service installation failed."
}

& sc.exe failure $ServiceName reset= 86400 actions= restart/10000/restart/30000/restart/60000 | Out-Null

& $WinSWExe start
if ($LASTEXITCODE -ne 0) {
    throw "Failed to start service $ServiceName. Check logs in $LogDir."
}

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
