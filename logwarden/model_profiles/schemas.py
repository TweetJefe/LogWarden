import re
from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import AfterValidator, AliasPath, BaseModel, ConfigDict, Field, StrictBool, model_validator

from logwarden.providers.configuration import CompatibleOutputMode, ProviderType
from logwarden.providers.contracts import MAX_MODEL_NAME_LENGTH


def printable(value: str) -> str:
    if not value.isprintable():
        raise ValueError("Invalid name")
    return value


def model_id(value: str) -> str:
    if "://" in value:
        raise ValueError("Use a model identifier instead of a URL")
    return printable(value)


def is_free_model(name: str) -> bool:
    return name == "openrouter/free" or re.fullmatch(r"[a-zA-Z0-9_~.-]+/[a-zA-Z0-9_.-]+:free", name) is not None


def supports_free_fallbacks(provider: ProviderType, primary: str, models: tuple[str, ...] | list[str]) -> bool:
    return not models or (provider == ProviderType.OPENROUTER and is_free_model(primary) and primary not in models)


def validate_free_models(models: tuple[str, ...]) -> tuple[str, ...]:
    if len(set(models)) != len(models) or not all(map(is_free_model, models)):
        raise ValueError("Choose distinct free OpenRouter models")
    return models


ProfileName = Annotated[str, Field(min_length=1, max_length=100), AfterValidator(printable)]
ModelName = Annotated[str, Field(min_length=1, max_length=MAX_MODEL_NAME_LENGTH), AfterValidator(model_id)]
FreeFallbackModels = Annotated[tuple[ModelName, ...], Field(max_length=3), AfterValidator(validate_free_models)]
Temperature = Annotated[float, Field(strict=True, ge=0, le=2, allow_inf_nan=False)]
AgentTimeout = Annotated[int, Field(strict=True, ge=1, le=3600)]
TokenLimit = Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)]


class ProfileCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: ProfileName
    provider_id: UUID
    model_name: ModelName
    free_fallback_models: FreeFallbackModels = ()
    temperature: Temperature | None = None
    timeout_seconds: AgentTimeout | None = None
    max_output_tokens: TokenLimit | None = Field(default=None, description="Upper bound per agent response.")
    is_enabled: StrictBool = True


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: ProfileName | None = None
    provider_id: UUID | None = None
    model_name: ModelName | None = None
    free_fallback_models: FreeFallbackModels | None = None
    temperature: Temperature | None = None
    timeout_seconds: AgentTimeout | None = None
    max_output_tokens: TokenLimit | None = None
    is_enabled: StrictBool | None = None

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        required = self.model_fields_set - {"temperature", "max_output_tokens", "timeout_seconds"}
        if not self.model_fields_set or any(getattr(self, field) is None for field in required):
            raise ValueError("Provide changes and omit unchanged fields")
        return self


class ProfileResponse(ProfileCreate):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True, extra="ignore")

    id: UUID
    provider_type: ProviderType = Field(validation_alias=AliasPath("provider", "provider_type"))
    provider_enabled: bool = Field(validation_alias=AliasPath("provider", "is_enabled"))
    created_at: datetime
    updated_at: datetime


class ProfileFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: UUID | None = None
    is_enabled: bool | None = None
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=2**63 - 1)


class ProfileSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True, extra="forbid", populate_by_name=True)

    id: UUID
    name: ProfileName
    provider_id: UUID
    provider_type: ProviderType = Field(validation_alias=AliasPath("provider", "provider_type"))
    base_url: str | None = Field(validation_alias=AliasPath("provider", "base_url"), repr=False)
    output_mode: CompatibleOutputMode | None = Field(validation_alias=AliasPath("provider", "output_mode"))
    model_name: ModelName
    free_fallback_models: FreeFallbackModels = ()
    temperature: Temperature | None
    timeout_seconds: AgentTimeout | None = None
    max_output_tokens: TokenLimit | None

    @model_validator(mode="after")
    def check_fallbacks(self) -> Self:
        if not supports_free_fallbacks(self.provider_type, self.model_name, self.free_fallback_models):
            raise ValueError("Free fallbacks require a distinct free OpenRouter primary model")
        return self

    def investigation_settings(self) -> dict:
        return {
            "model_profile": self.model_dump(mode="json"),
            "model_provider": self.provider_type.value,
            "model_name": self.model_name,
        }
