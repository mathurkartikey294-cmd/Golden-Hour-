param(
    [switch]$ResetDemo,
    [switch]$SkipFrontend
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Output "Created .env from .env.example (fill keys locally; never commit .env)."
}

if (-not (Test-Path ".venv")) {
    Write-Output "Creating Python virtual environment (.venv)..."
    python -m venv .venv
}

$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$VenvUvicorn = Join-Path $RepoRoot ".venv\Scripts\uvicorn.exe"
if (-not (Test-Path $VenvUvicorn)) {
    Write-Output "Installing backend requirements..."
    & $VenvPython -m pip install -r backend/requirements.txt
}

if ($ResetDemo) {
    & (Join-Path $PSScriptRoot "reset_demo.ps1")
}

Write-Output "Starting Golden Hour backend on http://localhost:8000 (SIMULATED)..."
$BackendProc = Start-Process -FilePath $VenvPython -ArgumentList "-m", "uvicorn", "backend.app.main:app", "--reload", "--port", "8000" -PassThru

if (-not $SkipFrontend) {
    $FrontendDir = Join-Path $RepoRoot "frontend"
    if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
        Write-Output "Installing frontend dependencies..."
        Push-Location $FrontendDir
        npm.cmd install --no-audit --no-fund
        Pop-Location
    }
    Write-Output "Starting Golden Hour frontend on http://localhost:3000 (SIMULATED)..."
    Start-Process -FilePath "npm.cmd" -ArgumentList "run", "dev" -WorkingDirectory $FrontendDir | Out-Null
}

Write-Output "Backend PID: $($BackendProc.Id). Health: http://localhost:8000/health"
