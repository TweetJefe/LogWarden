import httpx
from pydantic import SecretStr
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.providers.openrouter import OpenRouterProvider


def openrouter_model(model_name: str, api_key: SecretStr, client: httpx.AsyncClient) -> OpenRouterModel:
    provider = OpenRouterProvider(api_key=api_key.get_secret_value(), http_client=client)
    provider.client.max_retries = 2
    return OpenRouterModel(model_name, provider=provider)
