from decimal import Decimal
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from logwarden.evidence.code_access import SourcePaths
from logwarden.providers.configuration import CompatibleOutputMode, ProviderType, normalize_base_url
from logwarden.providers.privacy import ProviderPrivacy


DEFAULT_AGENT_OUTPUT_TOKENS = 1800
DEFAULT_AGENT_TIMEOUT_SECONDS = 60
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
    code_analysis_enabled: bool = False
    git_diff_include_code: bool = False
    git_context_include_code: bool = False
    git_code_tools_enabled: bool = False
    git_code_allowed_paths: SourcePaths = ()
    git_code_denied_paths: SourcePaths = ()
    git_code_max_tool_calls: int = Field(default=2, ge=0, le=2)
    git_code_max_tool_bytes: int = Field(default=4096, ge=0, le=4096)
    git_code_max_http_attempts: int = Field(default=5, ge=1, le=100)
    git_code_max_input_bytes: int = Field(default=131072, ge=1, le=2**31 - 1)
    git_code_max_output_tokens: int = Field(default=5400, ge=1, le=2**31 - 1)
    api_analysis_enabled: bool = False
    root_cause_analysis_enabled: bool = False
    git_lookback_hours: int = Field(default=24, ge=1, le=168)

    redis_url: str = "redis://127.0.0.1:16379/0"
    llm_local_only: bool = False
    llm_trust_docker_host: bool = False
    ollama_base_url: str = DEFAULT_OLLAMA_BASE_URL
    openai_compatible_base_url: str | None = None
    openai_compatible_api_key: SecretStr | None = None
    openai_compatible_output_mode: CompatibleOutputMode = "native"
    provider_encryption_key: SecretStr | None = Field(default=None, exclude=True, repr=False)
    openrouter_api_key: SecretStr | None = None
    openrouter_local_fallback: bool = True
    agent_timeout_seconds: int = Field(default=DEFAULT_AGENT_TIMEOUT_SECONDS, ge=1, le=3600)
    agent_default_output_tokens: int = Field(default=DEFAULT_AGENT_OUTPUT_TOKENS, ge=1, le=2**31 - 1)
    openrouter_max_attempts_per_run: int = Field(default=12, ge=1)
    openrouter_max_output_tokens_per_run: int = Field(default=21600, ge=1)
    openrouter_max_input_bytes_per_run: int = Field(default=262144, ge=1)
    openrouter_run_timeout_seconds: int = Field(default=300, ge=1, le=2**31 - 1)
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

    @property
    def provider_privacy(self) -> ProviderPrivacy:
        return ProviderPrivacy(self.llm_local_only, self.llm_trust_docker_host)

    @field_validator("ollama_base_url")
    @classmethod
    def validate_ollama_url(cls, value: str) -> str:
        return normalize_base_url(value, ProviderType.OLLAMA)

    @field_validator("openai_compatible_base_url")
    @classmethod
    def validate_compatible_url(cls, value: str | None) -> str | None:
        if not value or not value.strip():
            return None
        return normalize_base_url(value, ProviderType.OPENAI_COMPATIBLE)
