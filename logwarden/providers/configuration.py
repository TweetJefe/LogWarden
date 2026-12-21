from enum import StrEnum
from typing import Literal

from pydantic import AnyHttpUrl


class ProviderType(StrEnum):
    OPENROUTER = "openrouter"
    OLLAMA = "ollama"
    OPENAI_COMPATIBLE = "openai-compatible"


CompatibleOutputMode = Literal["native", "tool", "prompted"]


def normalize_base_url(value: str, provider_type: ProviderType) -> str:
    if provider_type == ProviderType.OPENROUTER:
        raise ValueError("OpenRouter uses a fixed endpoint")
    url = AnyHttpUrl(value)
    if url.username or url.password or url.query is not None or url.fragment is not None:
        raise ValueError("Model server URL must not contain credentials, query or fragment")
    if provider_type == ProviderType.OLLAMA and url.path not in ("/", "/v1", "/v1/"):
        raise ValueError("Use the Ollama server URL or its /v1 endpoint")
    if url.path and url.path.rstrip("/").endswith("/chat/completions"):
        raise ValueError("Use the API base URL without /chat/completions")
    return str(url).rstrip("/") + ("/v1" if url.path == "/" else "")
