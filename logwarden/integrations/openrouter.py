from decimal import Decimal, DecimalException

import httpx
from pydantic import SecretStr
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.providers.openrouter import OpenRouterProvider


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


def openrouter_model(model_name: str, api_key: SecretStr, client: httpx.AsyncClient) -> OpenRouterModel:
    provider = OpenRouterProvider(api_key=api_key.get_secret_value(), http_client=client)
    provider.client.max_retries = 2
    return OpenRouterModel(model_name, provider=provider)
