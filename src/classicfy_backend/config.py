from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CLASSICFY_", extra="ignore")

    database_url: SecretStr | None = None
    supabase_url: str | None = None
    supabase_publishable_key: SecretStr | None = None

    # AI user-embedding integration. Without ai_server_url the scheduler is disabled.
    ai_server_url: str | None = None
    ai_debounce_seconds: float = Field(default=2.0, ge=0)
    ai_connect_timeout_seconds: float = Field(default=3.0, gt=0)
    ai_read_timeout_seconds: float = Field(default=15.0, gt=0)
    ai_max_retries: int = Field(default=2, ge=0)
    # Delay before retry N (1-based); the last value is reused if the list is shorter.
    # Environment form is JSON, e.g. CLASSICFY_AI_RETRY_DELAYS_SECONDS=[2,5]
    ai_retry_delays_seconds: tuple[float, ...] = (2.0, 5.0)
    ai_max_concurrency: int = Field(default=2, ge=1)
