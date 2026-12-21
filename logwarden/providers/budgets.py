from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

ResourceLimit = Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)]


class ProviderLimits(BaseModel):
    max_http_attempts_per_run: ResourceLimit | None = None
    max_input_bytes_per_run: ResourceLimit | None = None
    max_output_tokens_per_run: ResourceLimit | None = None
    max_cost_per_run: Decimal | None = Field(
        default=None, ge=0, max_digits=24, decimal_places=12, allow_inf_nan=False,
        description="OpenRouter credits per investigation for this connection. Zero blocks paid reservations.",
    )


class ConnectionLimits(ProviderLimits):
    model_config = ConfigDict(frozen=True, from_attributes=True)

    id: UUID
