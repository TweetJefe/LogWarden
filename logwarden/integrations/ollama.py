from dataclasses import dataclass, field, replace

import httpx
from pydantic import SecretStr
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers.ollama import OllamaProvider

from logwarden.integrations.openai_compatible import CompatibleClient
from logwarden.providers.configuration import is_local_ollama_model
from logwarden.providers.contracts import PriceLimits, ProviderConfigurationError


@dataclass(frozen=True, slots=True)
class OllamaAdapter:
    base_url: str
    api_key: SecretStr | None = field(default=None, repr=False)

    name = "Ollama"
    supports_price_limits = False

    def create_model(
        self, model_name: str, *, client: httpx.AsyncClient, price_limits: PriceLimits | None,
    ) -> OpenAIChatModel:
        if not is_local_ollama_model(model_name):
            raise ProviderConfigurationError("Choose a local Ollama model installed on the worker's Ollama server")
        key = self.api_key.get_secret_value() if self.api_key else "ollama"
        sdk = CompatibleClient(base_url=self.base_url, api_key=key, http_client=client, max_retries=0)
        provider = OllamaProvider(openai_client=sdk)
        profile = OpenAIModelProfile.from_profile(provider.model_profile(model_name))
        return OpenAIChatModel(
            model_name, provider=provider,
            profile=replace(profile, default_structured_output_mode="native", supports_json_schema_output=True),
        )

    async def response_cost(self, response: httpx.Response) -> None:
        return None
