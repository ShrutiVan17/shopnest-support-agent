# One-command start on Windows: installs dependencies and opens the app.
if (-not (Test-Path .env)) { Copy-Item .env.example .env; Write-Host "Created .env - add your NVIDIA_API_KEY to it, then run this again."; exit }
python -m pip install -q -r requirements.txt
Start-Process "http://localhost:8000"
python -m uvicorn app.main:app --port 8000
