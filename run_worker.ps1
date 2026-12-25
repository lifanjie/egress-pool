param(
  [int]$Interval = 60
)
$env:STORAGE_BACKEND = "redis"
$env:REDIS_URL = "redis://localhost:6379/0"
$env:HEALTH_CHECK_INTERVAL_SECONDS = "$Interval"
python -m app.worker
