from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    redis_url: str = "redis://localhost:6379/0"
    storage_backend: str = "redis"
    api_keys: str = "change-me"
    health_check_interval_seconds: int = 60
    health_check_url: str = "https://httpbin.org/ip"
    lease_ttl_seconds: int = 60
    failure_cooldown_seconds: int = 300
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def api_key_set(self) -> set[str]:
        return {item.strip() for item in self.api_keys.split(",") if item.strip()}

settings = Settings()

