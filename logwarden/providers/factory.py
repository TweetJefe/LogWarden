from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal

import httpx
from pydantic import TypeAdapter
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings

from logwarden.providers.contracts import ModelProvider, ModelRequest, ProviderName

_provider_name = TypeAdapter(ProviderName)


class UnknownProviderError(ValueError):
    pass


class UnsupportedPriceLimitsError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class PreparedModel:
    model: Model = field(repr=False)
    max_tokens: int
    response_cost: Callable[[httpx.Response], Awaitable[Decimal | None]] = field(repr=False)

    @property
    def settings(self) -> ModelSettings:
        return ModelSettings(max_tokens=self.max_tokens)


class ModelFactory:
    def __init__(self, providers: Iterable[ModelProvider]):
        self._providers: dict[str, ModelProvider] = {}
        for provider in providers:
            name = _provider_name.validate_python(provider.name, strict=True)
            if name == "local":
                raise ValueError("The local log analyzer is not an LLM provider")
            if name in self._providers:
                raise ValueError(f"Duplicate model provider: {name}")
            self._providers[name] = provider

    def create(self, request: ModelRequest, *, client: httpx.AsyncClient) -> PreparedModel:
        provider = self._providers.get(request.provider)
        if provider is None:
            raise UnknownProviderError(f"Unknown model provider: {request.provider}")
        if request.price_limits is not None and not provider.supports_price_limits:
            raise UnsupportedPriceLimitsError(f"Provider {request.provider} cannot enforce price limits")
        model = provider.create_model(request.model_name, client=client, price_limits=request.price_limits)
        if not isinstance(model, Model):
            raise TypeError("Model provider must return a Pydantic AI model instance")
        return PreparedModel(
            model=model,
            max_tokens=request.max_tokens,
            response_cost=provider.response_cost,
        )
