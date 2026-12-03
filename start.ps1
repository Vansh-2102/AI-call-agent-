# One-command launcher for AI Bilingual Telephony Voice Agent
$ErrorActionPreference = "Stop"

if (-not (Test-Path ".venv")) {
    Write-Host "Creating virtual environment (.venv)..." -ForegroundColor Cyan
    python -m venv .venv
    .venv\Scripts\pip.exe install -r requirements.txt
}

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from .env.example - please add your API keys in .env." -ForegroundColor Yellow
}

if (-not (Test-Path "hostel_agent.db")) {
    Write-Host "Initializing and seeding hostel_agent.db..." -ForegroundColor Cyan
    .venv\Scripts\python.exe -m app.db.seed_data
}

Write-Host "Starting Control Center at http://localhost:8000 ..." -ForegroundColor Green
.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000
