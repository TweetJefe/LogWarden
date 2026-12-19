from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

from logwarden.users.schemas import NewPassword, Username


class LoginRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
    )

    username: Username
    password: SecretStr = Field(
        min_length=1,
        max_length=128,
        exclude=True,
    )


class PasswordChange(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    current_password: SecretStr = Field(
        min_length=1, max_length=128, exclude=True, description="Password of the signed-in user",
    )
    new_password: NewPassword

    @model_validator(mode="after")
    def validate_password_change(self) -> Self:
        if self.current_password == self.new_password:
            raise ValueError("Choose a different password")
        return self


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    refresh_token: SecretStr = Field(min_length=1, max_length=4096, exclude=True)


class TokenResponse(BaseModel):
    refresh_token: str = Field(repr=False)
    access_token: str = Field(repr=False)
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(gt=0)


class SessionResponse(BaseModel):
    id: UUID
    created_at: datetime
    refreshed_at: datetime | None
    expires_at: datetime
    is_current: bool
