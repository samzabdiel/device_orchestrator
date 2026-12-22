
$ErrorActionPreference = "Stop"

Set-Location "C:\Users\Sam Zabdiel\OneDrive\Projects\device_orchestrator_upgrade"

# Configure peer connection
$env:NEXUS_MCP_URL = "http://127.0.0.1:8100/mcp"

# Load Groq API key securely
$secureKey = Read-Host "Enter your Groq API key" -AsSecureString
$env:GROQ_API_KEY = [System.Net.NetworkCredential]::new("", $secureKey).Password

# Activate Python virtual environment
if (!(Test-Path ".\.venv\Scripts\Activate.ps1")) {
    throw "Orbit virtual environment not found."
}

. .\.venv\Scripts\Activate.ps1

Write-Host "`nStarting Orbit..." -ForegroundColor Green
Write-Host "Nexus MCP: $env:NEXUS_MCP_URL"

uvicorn web:api --host 127.0.0.1 --port 8000
