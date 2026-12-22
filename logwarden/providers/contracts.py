from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Protocol

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

if TYPE_CHECKING:
    import httpx
    from pydantic_ai.models import Model

MAX_MODEL_NAME_LENGTH = 200

ProviderName = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$"),
]


class PriceLimits(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)

    prompt_per_million: int = Field(ge=0)
    completion_per_million: int = Field(ge=0)


class ModelRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)

    provider: ProviderName
    model_name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_MODEL_NAME_LENGTH)]
    max_tokens: int = Field(gt=0)
    price_limits: PriceLimits | None = None


class ProviderConfigurationError(ValueError):
    pass


class ModelProvider(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def supports_price_limits(self) -> bool: ...

    def create_model(
        self, model_name: str, *, client: httpx.AsyncClient, price_limits: PriceLimits | None,
    ) -> Model: ...

    async def response_cost(self, response: httpx.Response) -> Decimal | None: ...
