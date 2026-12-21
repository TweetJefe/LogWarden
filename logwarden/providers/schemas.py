from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from logwarden.providers.configuration import CompatibleOutputMode, ProviderType, normalize_base_url


class ProviderSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, from_attributes=True, str_strip_whitespace=True, hide_input_in_errors=True,
    )

    name: str = Field(min_length=1, max_length=100)
    provider_type: ProviderType
    base_url: str | None = Field(default=None, max_length=2048, validate_default=True)
    output_mode: CompatibleOutputMode | None = Field(default=None, validate_default=True)
    is_enabled: bool = True
    is_default: bool = False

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
