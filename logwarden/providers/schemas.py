from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictBool, ValidationInfo, field_validator, model_validator

from logwarden.providers.budgets import ProviderLimits
from logwarden.providers.configuration import CompatibleOutputMode, ProviderType, normalize_base_url
from logwarden.providers.contracts import MAX_MODEL_NAME_LENGTH


class ProviderSettings(ProviderLimits):
    model_config = ConfigDict(
        extra="forbid", frozen=True, from_attributes=True, str_strip_whitespace=True, hide_input_in_errors=True,
    )

    name: str = Field(min_length=1, max_length=100)
    provider_type: ProviderType
    base_url: str | None = Field(default=None, max_length=2048, validate_default=True)
    output_mode: CompatibleOutputMode | None = Field(default=None, validate_default=True)
    is_enabled: StrictBool = True
    is_default: StrictBool = False

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        if not value.isprintable():
            raise ValueError("Invalid provider name")
        return value

    @field_validator("base_url")
    @classmethod
    def check_endpoint(cls, value: str | None, info: ValidationInfo) -> str | None:
        kind = info.data.get("provider_type")
        if kind is None:
            return value
        if value is None:
            if kind != ProviderType.OPENROUTER:
                raise ValueError("This provider requires a base URL")
            return None
        normalized = normalize_base_url(value, kind)
        if len(normalized) > 2048:
            raise ValueError("Base URL is too long")
        return normalized

    @field_validator("output_mode")
    @classmethod
    def check_output_mode(cls, value: CompatibleOutputMode | None, info: ValidationInfo) -> CompatibleOutputMode | None:
        if info.data.get("provider_type") == ProviderType.OPENAI_COMPATIBLE:
            return value or "native"
        if value is not None:
            raise ValueError("Only OpenAI-compatible servers support configurable output modes")
        return None

    @model_validator(mode="after")
    def check_cost_support(self) -> Self:
        if self.max_cost_per_run is not None and self.provider_type != ProviderType.OPENROUTER:
            raise ValueError("Only OpenRouter supports a cost limit")
        return self


class ProviderCreate(ProviderSettings):
    api_key: SecretStr | None = Field(default=None, exclude=True, repr=False)


class ProviderUpdate(ProviderLimits):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)

    name: str | None = Field(default=None, min_length=1, max_length=100)
    provider_type: ProviderType | None = None
    base_url: str | None = Field(default=None, max_length=2048)
    output_mode: CompatibleOutputMode | None = None
    is_enabled: StrictBool | None = None
    is_default: StrictBool | None = None
    api_key: SecretStr | None = Field(
        default=None, exclude=True, repr=False,
        description="Omit to keep the stored key, send null to clear it or a new key to replace it.",
    )

    @model_validator(mode="after")
    def check_changes(self) -> Self:
        required = self.model_fields_set - {"api_key", "base_url", "output_mode"} - ProviderLimits.model_fields.keys()
        if not self.model_fields_set or any(getattr(self, key) is None for key in required):
            raise ValueError("Provide at least one field and omit unchanged fields")
        return self

    def apply_to(self, current: ProviderSettings) -> ProviderSettings:
        changes = self.model_dump(exclude_unset=True)
        if self.provider_type is not None and self.provider_type != current.provider_type:
            changes.setdefault("base_url", None)
            changes.setdefault("output_mode", None)
        return ProviderSettings.model_validate(current.model_dump() | changes)


class ProviderResponse(ProviderSettings):
    id: UUID
    created_at: datetime
    updated_at: datetime
    has_api_key: bool = Field(description="Whether a key is stored in PostgreSQL for this connection.")


class ConnectionStatus(StrEnum):
    OK = "ok"
    DISABLED = "disabled"
    MISSING_KEY = "missing_key"
    INVALID_KEY = "invalid_key"
    FORBIDDEN = "forbidden"
    INSUFFICIENT_CREDITS = "insufficient_credits"
    ENDPOINT_NOT_FOUND = "endpoint_not_found"
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    UNREACHABLE = "unreachable"
    INVALID_RESPONSE = "invalid_response"
    PROVIDER_ERROR = "provider_error"


class ProviderCheckResponse(BaseModel):
    status: ConnectionStatus
    latency_ms: int | None = Field(default=None, ge=0, description="Null if no HTTP request was attempted.")


class ProviderModel(BaseModel):
    id: str = Field(min_length=1, max_length=MAX_MODEL_NAME_LENGTH)
    name: str = Field(min_length=1, max_length=256)
    context_length: int | None = Field(default=None, gt=0)


class ProviderModelsResponse(ProviderCheckResponse):
    models: list[ProviderModel] = Field(default_factory=list)


class ProviderFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_type: ProviderType | None = None
    is_enabled: bool | None = None
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=2**63 - 1)
