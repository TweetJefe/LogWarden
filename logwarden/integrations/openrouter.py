from dataclasses import dataclass, field
from decimal import Decimal, DecimalException

import httpx
from pydantic import SecretStr
from pydantic_ai.models.openrouter import OpenRouterModel, OpenRouterModelSettings
from pydantic_ai.providers.openrouter import OpenRouterProvider

from logwarden.providers.contracts import PriceLimits, ProviderConfigurationError


async def response_cost(response: httpx.Response) -> Decimal | None:
    await response.aread()
    try:
        body = response.json(parse_float=Decimal, parse_int=Decimal)
    except (ValueError, DecimalException, RecursionError):
        return None
    usage = body.get("usage") if isinstance(body, dict) else None
    value = usage.get("cost") if isinstance(usage, dict) else None
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        return None
    if value.is_zero():
        return Decimal(0)
    if abs(value.adjusted()) > 100:
        return None
    return value


@dataclass(frozen=True, slots=True)
class OpenRouterAdapter:
    api_key: SecretStr | None = field(repr=False)

    name = "OpenRouter"
    supports_price_limits = True
    response_cost = staticmethod(response_cost)

    def create_model(
        self, model_name: str, *, client: httpx.AsyncClient, price_limits: PriceLimits | None,
    ) -> OpenRouterModel:
        if self.api_key is None or not self.api_key.get_secret_value().strip():
            raise ProviderConfigurationError("Set OPENROUTER_API_KEY on the worker to generate an AI report")

        settings = OpenRouterModelSettings()
        if model_name == "google/gemma-4-31b-it:free":
            settings["openrouter_reasoning"] = {"enabled": False}
        if price_limits is not None:
            settings["openrouter_provider"] = {"max_price": {
                "prompt": price_limits.prompt_per_million,
                "completion": price_limits.completion_per_million,
                "request": 0,
            }}
        provider = OpenRouterProvider(api_key=self.api_key.get_secret_value(), http_client=client)
        provider.client.max_retries = 2
        return OpenRouterModel(model_name, provider=provider, settings=settings)
