import re
from typing import Annotated, Self
from uuid import UUID

from pydantic import (
    AfterValidator, AnyHttpUrl, AwareDatetime, BaseModel, ConfigDict, Field, SecretStr, StrictBool, ValidationInfo,
    field_validator, model_validator,
)

from logwarden.git_integrations.enums import GitProviderType, RepositoryVisibility


def printable(value: str) -> str:
    if not value.isprintable():
        raise ValueError("Invalid connection name")
    return value


ConnectionName = Annotated[str, Field(min_length=1, max_length=100), AfterValidator(printable)]


class GitConnectionSettings(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True, from_attributes=True,
    )

    name: ConnectionName
    provider_type: GitProviderType
    base_url: str | None
    is_enabled: StrictBool

    @field_validator("base_url")
    @classmethod
    def normalize_url(cls, value: str | None, info: ValidationInfo) -> str:
        github = info.data.get("provider_type") == GitProviderType.GITHUB
        if value is None:
            return "https://github.com" if github else "https://gitlab.com"
        if (
            not value.isprintable()
            or not re.fullmatch(r"https://[^/\\@?#%\s]+(?:/[a-zA-Z0-9._~-]+)*/?", value, re.IGNORECASE)
            or any(part in {".", ".."} for part in value.split("/"))
        ):
            raise ValueError("Use an HTTPS instance URL without credentials, query or fragment")
        url = AnyHttpUrl(value)
        normalized = str(url).rstrip("/")
        if github and normalized != "https://github.com":
            raise ValueError("GitHub uses a fixed URL")
        if len(normalized) > 2048:
            raise ValueError("Instance URL is too long")
        return normalized


class GitConnectionCreate(GitConnectionSettings):
    base_url: str | None = Field(default=None, max_length=2048, validate_default=True)
    is_enabled: StrictBool = True


class GitConnectionFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_type: GitProviderType | None = None
    is_enabled: bool | None = None
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=2**63 - 1)


class GitConnectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True)

    name: ConnectionName | None = None
    is_enabled: StrictBool | None = None

    @model_validator(mode="after")
    def check_changes(self) -> Self:
        if not self.model_fields_set or any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Provide at least one field and omit unchanged fields")
        return self


class GitConnectionResponse(GitConnectionSettings):
    id: UUID
    base_url: str = Field(max_length=2048)
    has_token: bool
    created_at: AwareDatetime
    updated_at: AwareDatetime


class GitTokenUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    token: SecretStr | None = Field(exclude=True, repr=False, description="Set a token or send null to remove it.")

    @field_validator("token")
    @classmethod
    def validate_token(cls, token: SecretStr | None) -> SecretStr | None:
        if token is not None:
            value = token.get_secret_value()
            if not 1 <= len(value) <= 4096 or not value.isascii() or not value.isprintable() or " " in value:
                raise ValueError("Invalid Git access token")
        return token


GitExternalId = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]


class GitRepositoryMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True, hide_input_in_errors=True)

    external_id: GitExternalId
    full_path: str = Field(min_length=3, max_length=1024, pattern=r"^[a-zA-Z0-9._-]+(/[a-zA-Z0-9._-]+)+$")
    default_branch: str | None = Field(default=None, min_length=1, max_length=512)
    visibility: RepositoryVisibility

    @field_validator("full_path")
    @classmethod
    def check_path(cls, value: str) -> str:
        if any(part.casefold() in {".", "..", ".git"} for part in value.split("/")):
            raise ValueError("Invalid repository path")
        return value

    @field_validator("default_branch")
    @classmethod
    def check_branch(cls, value: str | None) -> str | None:
        if value is not None and (
            not value.isprintable() or value.startswith("-") or value.endswith(".")
            or ".." in value or "@{" in value or any(char in " ~^:?*[\\" for char in value)
            or any(not part or part.startswith(".") or part.endswith(".lock") for part in value.split("/"))
        ):
            raise ValueError("Invalid default branch")
        return value


class GitRepositoryCreate(GitRepositoryMetadata):
    connection_id: UUID


class GitRepositoryResponse(GitRepositoryCreate):
    id: UUID
    created_at: AwareDatetime
    updated_at: AwareDatetime
