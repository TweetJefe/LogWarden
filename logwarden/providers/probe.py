import asyncio
import json
from time import monotonic_ns

import httpx
from pydantic import SecretStr

from logwarden.providers.configuration import ProviderType
from logwarden.providers.schemas import ConnectionStatus, ProviderCheckResponse, ProviderSettings

TIMEOUT_SECONDS = 5
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
HTTP_ERRORS = {
    401: ConnectionStatus.INVALID_KEY,
    402: ConnectionStatus.INSUFFICIENT_CREDITS,
    403: ConnectionStatus.FORBIDDEN,
    404: ConnectionStatus.ENDPOINT_NOT_FOUND,
    408: ConnectionStatus.TIMEOUT,
    429: ConnectionStatus.RATE_LIMITED,
    504: ConnectionStatus.TIMEOUT,
}


async def _check_response(response: httpx.Response, kind: ProviderType) -> ConnectionStatus:
    if response.status_code == 401 and "Authorization" not in response.request.headers:
        return ConnectionStatus.MISSING_KEY
    if response.status_code != 200:
        return HTTP_ERRORS.get(response.status_code, ConnectionStatus.PROVIDER_ERROR)
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        return ConnectionStatus.INVALID_RESPONSE
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
            return ConnectionStatus.INVALID_RESPONSE
        body.extend(chunk)
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return ConnectionStatus.INVALID_RESPONSE
    if not isinstance(payload, dict) or "error" in payload:
        return ConnectionStatus.INVALID_RESPONSE
    data = payload.get("data")
    if kind == ProviderType.OPENROUTER:
        valid = isinstance(data, dict) and isinstance(data.get("label"), str)
    else:
        valid = isinstance(data, list) and all(
            isinstance(item, dict) and isinstance(item.get("id"), str) and bool(item["id"].strip()) for item in data
        )
    return ConnectionStatus.OK if valid else ConnectionStatus.INVALID_RESPONSE


async def check_connection(config: ProviderSettings, api_key: SecretStr | None) -> ProviderCheckResponse:
    if not config.is_enabled:
        return ProviderCheckResponse(status=ConnectionStatus.DISABLED)

    router = config.provider_type == ProviderType.OPENROUTER
    key = api_key.get_secret_value().strip() if api_key else ""
    if router and not key:
        return ProviderCheckResponse(status=ConnectionStatus.MISSING_KEY)
    url = "https://openrouter.ai/api/v1/key" if router else f"{config.base_url}/models"
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if key:
        if not key.isascii() or not key.isprintable():
            return ProviderCheckResponse(status=ConnectionStatus.INVALID_KEY)
        headers["Authorization"] = f"Bearer {key}"

    started = monotonic_ns()
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            async with httpx.AsyncClient(
                timeout=TIMEOUT_SECONDS, follow_redirects=False, trust_env=router,
            ) as client:
                async with client.stream("GET", url, headers=headers) as response:
                    status = await _check_response(response, config.provider_type)
    except (TimeoutError, httpx.TimeoutException):
        status = ConnectionStatus.TIMEOUT
    except (httpx.RequestError, httpx.InvalidURL, OSError):
        status = ConnectionStatus.UNREACHABLE
    return ProviderCheckResponse(status=status, latency_ms=(monotonic_ns() - started) // 1_000_000)
