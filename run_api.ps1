param(
  [int]$Port = 8000
)
$env:STORAGE_BACKEND = "memory"
$env:API_KEYS = "local-dev-key"
$env:ADMIN_API_KEYS = "local-admin-key"
$env:DOCS_ENABLED = "true"
python -m uvicorn app.main:app --host 127.0.0.1 --port $Port
