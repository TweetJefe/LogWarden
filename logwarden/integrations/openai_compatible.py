from dataclasses import dataclass, field
from typing import cast

import httpx
from openai import AsyncOpenAI, Omit
from pydantic import SecretStr
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.profiles.openai import OpenAIJsonSchemaTransformer, OpenAIModelProfile
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

from logwarden.providers.configuration import CompatibleOutputMode
from logwarden.providers.contracts import PriceLimits, ProviderConfigurationError


class CompatibleClient(AsyncOpenAI):
    @property
    def default_headers(self) -> dict[str, str | Omit]:
        return {"Accept": "application/json", "Content-Type": "application/json", **self.auth_headers}


@dataclass(frozen=True, slots=True)
class OpenAICompatibleAdapter:
    base_url: str | None = field(default=None, repr=False)
    api_key: SecretStr | None = field(default=None, repr=False)
    output_mode: CompatibleOutputMode = "native"

    name = "OpenAI-compatible"
    supports_price_limits = False

    def create_model(
        self, model_name: str, *, client: httpx.AsyncClient, price_limits: PriceLimits | None,
    ) -> OpenAIChatModel:
        if not self.base_url or not self.base_url.strip():
            raise ProviderConfigurationError("Set OPENAI_COMPATIBLE_BASE_URL on the worker to use this provider")
        if "://" in model_name:
            raise ProviderConfigurationError("Use a model identifier instead of a URL")
        key = self.api_key.get_secret_value().strip() if self.api_key else ""
        sdk = CompatibleClient(
            base_url=self.base_url, api_key=key or "unused", http_client=client, max_retries=0,
        )
        settings = ModelSettings()
        if not key:
            settings["extra_headers"] = cast(dict[str, str], {"Authorization": Omit()})
        profile = OpenAIModelProfile(
            default_structured_output_mode=self.output_mode,
            supports_json_schema_output=True,
            json_schema_transformer=OpenAIJsonSchemaTransformer,
            openai_supports_strict_tool_definition=False,
            openai_supports_tool_choice_required=False,
        )
        return OpenAIChatModel(
            model_name, provider=OpenAIProvider(openai_client=sdk), profile=profile, settings=settings,
        )

    async def response_cost(self, response: httpx.Response) -> None:
        return None
