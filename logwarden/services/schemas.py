from datetime import datetime
from pathlib import PureWindowsPath
from typing import Annotated, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, model_validator

from logwarden.services.enums import Environment


def relative_log_path(value: str) -> str:
    if any(ord(char) < 32 or char in '\\:*?"<>|' for char in value):
        raise ValueError("Use a relative path with forward slashes")
    for part in value.split("/"):
        if not part or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved():
            raise ValueError("Invalid log path component")
    return value


ServiceName = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")]
Description = Annotated[str, Field(max_length=2000, pattern=r"^[^\x00]*$")]
LogPath = Annotated[str, Field(min_length=1, max_length=1024), AfterValidator(relative_log_path)]
OpenRouterModelName = Annotated[
    str, Field(min_length=3, max_length=200, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*/[a-zA-Z0-9][a-zA-Z0-9._:-]*$"),
]


class AutomaticModel(BaseModel):
    auto_model_profile_id: UUID | None = None
    auto_openrouter_model: OpenRouterModelName | None = None

    @model_validator(mode="after")
    def check_model_source(self) -> Self:
        if self.auto_model_profile_id is not None and self.auto_openrouter_model is not None:
            raise ValueError("Choose either a saved profile or a legacy OpenRouter model")
        return self


class ServiceCreate(AutomaticModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: ServiceName
    description: Description = ""
    environment: Environment
    log_path: LogPath
    is_monitoring_enabled: StrictBool = False
    auto_investigation: StrictBool = False


class ServiceUpdate(AutomaticModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: ServiceName | None = None
    description: Description | None = None
    environment: Environment | None = None
    log_path: LogPath | None = None
    is_monitoring_enabled: StrictBool | None = None
    auto_investigation: StrictBool | None = None

    @model_validator(mode="after")
    def validate_changes(self) -> Self:
        required = self.model_fields_set - {"auto_model_profile_id", "auto_openrouter_model"}
        if not self.model_fields_set or any(getattr(self, key) is None for key in required):
            raise ValueError("Provide at least one field and omit unchanged fields")
        return self


class ServiceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str
    environment: Environment
    log_path: str
    is_monitoring_enabled: bool
    auto_investigation: bool
    auto_model_profile_id: UUID | None = None
    auto_openrouter_model: str | None
    created_at: datetime
    updated_at: datetime


class MonitoringStatus(BaseModel):
    service_id: UUID
    is_monitoring_enabled: bool
    byte_offset: int = 0
    entries_read: int = 0
    invalid_lines: int = 0
    last_checked_at: datetime | None = None
    last_error: str | None = None


class ServiceFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    search: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9._-]+$")
    environment: Environment | None = None
    is_monitoring_enabled: bool | None = None
    auto_investigation: bool | None = None
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=2**63 - 1)
