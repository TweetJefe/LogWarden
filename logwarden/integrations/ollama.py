from dataclasses import dataclass, replace

import httpx
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers.ollama import OllamaProvider

from logwarden.integrations.openai_compatible import CompatibleClient
from logwarden.providers.contracts import PriceLimits, ProviderConfigurationError


@dataclass(frozen=True, slots=True)
class OllamaAdapter:
    base_url: str

    name = "Ollama"
    supports_price_limits = False

    def create_model(
        self, model_name: str, *, client: httpx.AsyncClient, price_limits: PriceLimits | None,
    ) -> OpenAIChatModel:
        if model_name.casefold().endswith((":cloud", "-cloud")) or "://" in model_name:
            raise ProviderConfigurationError("Choose a local Ollama model installed on the worker's Ollama server")
        sdk = CompatibleClient(base_url=self.base_url, api_key="ollama", http_client=client, max_retries=0)
        provider = OllamaProvider(openai_client=sdk)
        profile = OpenAIModelProfile.from_profile(provider.model_profile(model_name))
        return OpenAIChatModel(
            model_name, provider=provider,
            profile=replace(profile, default_structured_output_mode="native", supports_json_schema_output=True),
        )

    async def response_cost(self, response: httpx.Response) -> None:
        return None
