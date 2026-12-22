from dataclasses import dataclass
from ipaddress import ip_address

import httpx

from logwarden.providers.configuration import ProviderType, is_local_ollama_model
from logwarden.providers.exceptions import ProviderConflictError

BLOCKED_MESSAGE = "External model access is disabled by the local-only policy"


class ExternalProviderBlocked(ProviderConflictError):
    def __init__(self):
        super().__init__(BLOCKED_MESSAGE)


@dataclass(frozen=True, slots=True)
class ProviderPrivacy:
    local_only: bool = False
    trust_docker_host: bool = False

    def for_run(self, local_only: bool) -> "ProviderPrivacy":
        return ProviderPrivacy(self.local_only or local_only, self.trust_docker_host)

    def check_model(self, provider: str, model_name: str) -> None:
        if not self.local_only:
            return
        kind = provider.casefold().replace("_", "-")
        if kind == "local":
            return
        if kind not in (ProviderType.OLLAMA, ProviderType.OPENAI_COMPATIBLE):
            raise ExternalProviderBlocked()
        if not is_local_ollama_model(model_name.strip()):
            raise ExternalProviderBlocked()

    def endpoint(self, provider: ProviderType, base_url: str | None) -> str | None:
        if not self.local_only:
            return base_url
        if provider not in (ProviderType.OLLAMA, ProviderType.OPENAI_COMPATIBLE) or not base_url:
            raise ExternalProviderBlocked()
        try:
            url = httpx.URL(base_url)
        except httpx.InvalidURL:
            raise ExternalProviderBlocked() from None
        if url.scheme not in ("http", "https") or url.userinfo:
            raise ExternalProviderBlocked()
        if url.host == "localhost":
            url = url.copy_with(host="127.0.0.1")
        self.check_host(url.host)
        return str(url)

    def check_host(self, host: str) -> None:
        if self.trust_docker_host and host == "host.docker.internal":
            return
        try:
            if ip_address(host).is_loopback:
                return
        except ValueError:
            pass
        raise ExternalProviderBlocked()

    async def guard_request(self, request: httpx.Request) -> None:
        if self.local_only:
            self.check_host(request.url.host)
