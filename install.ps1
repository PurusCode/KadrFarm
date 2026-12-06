[CmdletBinding()]
param(
    [switch]$SkipTests
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

Write-Host 'KadrFarm full project setup (Python 3.12/3.13, Kokoro, Playwright)' -ForegroundColor Cyan

$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPython)) {
    $selectedPythonCommand = $null
    $selectedPythonArgs = @()

    $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($launcher) {
        foreach ($candidateVersion in @('3.13', '3.12')) {
            & $launcher.Source "-$candidateVersion" -c "import struct,sys; print(sys.version.split()[0]); assert sys.version_info[:2] == tuple(map(int, '$candidateVersion'.split('.'))) and struct.calcsize('P') == 8"
            if ($LASTEXITCODE -eq 0) {
                $selectedPythonCommand = $launcher.Source
                $selectedPythonArgs = @("-$candidateVersion")
                break
            }
        }
    }

    if (-not $selectedPythonCommand) {
        $pythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
        if ($pythonCommand) {
            & $pythonCommand.Source -c "import struct,sys; print(sys.version.split()[0]); assert (3,12) <= sys.version_info[:2] < (3,14) and struct.calcsize('P') == 8"
            if ($LASTEXITCODE -eq 0) {
                $selectedPythonCommand = $pythonCommand.Source
                $selectedPythonArgs = @()
            }
        }
    }

    if (-not $selectedPythonCommand) {
        throw 'Python 3.12 or 3.13 x64 is required. Install it or make python.exe/py.exe available on PATH.'
    }

    $venvCreateArgs = @()
    if ($selectedPythonArgs.Count -gt 0) {
        $venvCreateArgs += $selectedPythonArgs
    }
    $venvCreateArgs += @('-m', 'venv', '.venv')
    & $selectedPythonCommand @venvCreateArgs
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not create the project virtual environment.'
    }
}

$venvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $venvPython)) {
    throw 'The virtual environment Python executable was not created.'
}
& $venvPython -c "import struct,sys; assert (3,12) <= sys.version_info[:2] < (3,14); assert struct.calcsize('P') == 8; print('Using Python', sys.version.split()[0])"
if ($LASTEXITCODE -ne 0) {
    throw 'The project virtual environment must use 64-bit Python 3.12 or 3.13.'
}

Write-Host 'Installing KadrFarm, Kokoro TTS, tests and Visual Renderer dependencies...' -ForegroundColor Cyan
& $venvPython -m pip install --upgrade pip setuptools wheel
if ($LASTEXITCODE -ne 0) {
    throw 'Could not upgrade pip/setuptools/wheel.'
}
& $venvPython -m pip install -e '.[tts,test,visual]'
if ($LASTEXITCODE -ne 0) {
    throw 'Dependency installation failed. Review the pip output and retry after fixing the reported dependency/network issue.'
}

if (-not (Test-Path -LiteralPath '.env')) {
    if (-not (Test-Path -LiteralPath '.env.example')) {
        throw '.env.example is missing; cannot create the local environment file.'
    }
    Copy-Item -LiteralPath '.env.example' -Destination '.env'
    Write-Host 'Created .env from .env.example. Add your own API keys locally; the installer never writes keys.' -ForegroundColor Yellow
}
else {
    Write-Host 'Existing .env preserved.' -ForegroundColor Green
}

$browserProbe = "import os; from playwright.sync_api import sync_playwright; p=sync_playwright().start(); e=p.chromium.executable_path; p.stop(); print(e); raise SystemExit(0 if os.path.isfile(e) else 1)"
& $venvPython -c $browserProbe
$browserProbeExit = $LASTEXITCODE
if ($browserProbeExit -ne 0) {
    Write-Host 'Installing Playwright Chromium...' -ForegroundColor Cyan
    & $venvPython -m playwright install chromium
    if ($LASTEXITCODE -ne 0) {
        throw 'Playwright Chromium installation failed.'
    }
}
else {
    Write-Host 'Playwright Chromium already installed.' -ForegroundColor Green
}

if (-not $SkipTests) {
    Write-Host 'Running the complete automated test suite...' -ForegroundColor Cyan
    & $venvPython -m pytest -q -rs
    if ($LASTEXITCODE -ne 0) {
        throw 'The automated test suite failed. Review the failing test before production.'
    }
}

Write-Host ''
Write-Host 'KadrFarm setup completed.' -ForegroundColor Green
Write-Host 'Next checks:'
Write-Host '  .\.venv\Scripts\python.exe -m kadr_farm.cli doctor'
Write-Host '  .\.venv\Scripts\python.exe -m kadr_farm.project_orchestrator_v2 --help'
Write-Host 'Note: FFmpeg/FFprobe and local Kokoro/RUAccent model files are checked by doctor; model weights are not bundled or downloaded by this installer.'
