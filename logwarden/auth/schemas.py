from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from logwarden.users.schemas import Username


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


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    refresh_token: SecretStr = Field(min_length=1, max_length=4096, exclude=True)


class TokenResponse(BaseModel):
    refresh_token: str = Field(repr=False)
    access_token: str = Field(repr=False)
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(gt=0)
