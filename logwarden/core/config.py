from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import AnyHttpUrl, Field, SecretStr, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


CompatibleOutputMode = Literal["native", "tool", "prompted"]

DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434/v1"
DEFAULT_AUTO_INVESTIGATIONS_PER_HOUR = 10
DEFAULT_CONCURRENT_INVESTIGATIONS = 3


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
    )

    log_storage_dir: Path = Path("data/logs")
    log_source_root: Path = Path("data/log-sources")
    log_sources: dict[str, Path] = Field(default_factory=dict)
    git_source_root: Path = Path("data/git-sources")
    git_sources: dict[str, Path] = Field(default_factory=dict)
    git_analysis_enabled: bool = False
    api_analysis_enabled: bool = False
    root_cause_analysis_enabled: bool = False
    git_lookback_hours: int = Field(default=24, ge=1, le=168)

    redis_url: str = "redis://127.0.0.1:16379/0"
    ollama_base_url: str = DEFAULT_OLLAMA_BASE_URL
    openai_compatible_base_url: str | None = None
    openai_compatible_api_key: SecretStr | None = None
    openai_compatible_output_mode: CompatibleOutputMode = "native"
    openrouter_api_key: SecretStr | None = None
    openrouter_local_fallback: bool = True
    openrouter_max_attempts_per_run: int = Field(default=12, ge=1)
    openrouter_max_output_tokens_per_run: int = Field(default=21600, ge=1)
    openrouter_max_input_bytes_per_run: int = Field(default=262144, ge=1)
    openrouter_run_timeout_seconds: int = Field(default=120, ge=1)
    openrouter_max_concurrent_investigations: int = Field(default=DEFAULT_CONCURRENT_INVESTIGATIONS, ge=0)
    openrouter_max_auto_investigations_per_hour: int = Field(default=DEFAULT_AUTO_INVESTIGATIONS_PER_HOUR, ge=0)
    openrouter_max_cost_per_run: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    openrouter_budget_warning_percent: int = Field(default=80, ge=1, le=99)
    openrouter_max_cost_per_day: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    openrouter_max_cost_per_month: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    openrouter_max_prompt_price_per_million: int = Field(default=1, ge=1)
    openrouter_max_completion_price_per_million: int = Field(default=5, ge=1)
    database_url: str

    login_account_limit: int = Field(default=5, ge=1, le=100000)
    login_ip_limit: int = Field(default=30, ge=1, le=100000)
    login_window_seconds: int = Field(default=60, ge=1, le=86400)

    jwt_secret_key: SecretStr | None = None

    jwt_refresh_token_expire_days: int = Field(default=7, gt=0, le=3650)

    jwt_access_token_expire_minutes: int = Field(
        default=15,
        gt=0,
    )

    @field_validator("ollama_base_url", "openai_compatible_base_url")
    @classmethod
    def validate_model_base_url(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None or (info.field_name == "openai_compatible_base_url" and not value.strip()):
            return None
        url = AnyHttpUrl(value)
        if url.username or url.password or url.query is not None or url.fragment is not None:
            raise ValueError("Model server URL must not contain credentials, query or fragment")
        if info.field_name == "ollama_base_url" and url.path not in ("/", "/v1", "/v1/"):
            raise ValueError("Use the Ollama server URL or its /v1 endpoint")
        if url.path and url.path.rstrip("/").endswith("/chat/completions"):
            raise ValueError("Use the API base URL without /chat/completions")
        return str(url).rstrip("/") + ("/v1" if url.path == "/" else "")
