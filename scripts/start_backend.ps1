param(
    [switch]$NoReload
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$python = $null
foreach ($candidate in @(".venv\Scripts\python.exe", "venv\Scripts\python.exe")) {
    if (Test-Path $candidate) { $python = $candidate; break }
}
if (-not $python) { $python = "python" }

$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"

# Dev default: reload on backend/* changes. Use -NoReload for a long-running
# background process (weekly jobs may hold the market DB, restarting is noisy).
$uvicornArgs = @(
    "-m", "uvicorn", "app.main:app",
    "--app-dir", "backend",
    "--host", "127.0.0.1",
    "--port", "8010"
)
if (-not $NoReload) {
    $uvicornArgs += @("--reload", "--reload-dir", "backend")
    Write-Host "Starting PersonalTrading backend (reload) on http://127.0.0.1:8010"
} else {
    Write-Host "Starting PersonalTrading backend on http://127.0.0.1:8010"
}

& $python @uvicornArgs
