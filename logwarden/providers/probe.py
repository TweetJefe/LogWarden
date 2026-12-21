import asyncio
import json
from time import monotonic_ns

import httpx
from pydantic import SecretStr

from logwarden.providers.configuration import ProviderType
from logwarden.providers.schemas import ConnectionStatus, ProviderCheckResponse, ProviderSettings

TIMEOUT_SECONDS = 5
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_CATALOG_BYTES = 8 * 1024 * 1024
HTTP_ERRORS = {
    401: ConnectionStatus.INVALID_KEY,
    402: ConnectionStatus.INSUFFICIENT_CREDITS,
    403: ConnectionStatus.FORBIDDEN,
    404: ConnectionStatus.ENDPOINT_NOT_FOUND,
    408: ConnectionStatus.TIMEOUT,
    429: ConnectionStatus.RATE_LIMITED,
    504: ConnectionStatus.TIMEOUT,
}


async def _read_metadata(
    response: httpx.Response, *, key_info: bool, max_bytes: int,
) -> tuple[ConnectionStatus, list[dict]]:
    if response.status_code == 401 and "Authorization" not in response.request.headers:
        return ConnectionStatus.MISSING_KEY, []
    if response.status_code != 200:
        return HTTP_ERRORS.get(response.status_code, ConnectionStatus.PROVIDER_ERROR), []
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        return ConnectionStatus.INVALID_RESPONSE, []
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > max_bytes:
            return ConnectionStatus.INVALID_RESPONSE, []
        body.extend(chunk)
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return ConnectionStatus.INVALID_RESPONSE, []
    if not isinstance(payload, dict) or "error" in payload:
        return ConnectionStatus.INVALID_RESPONSE, []
    data = payload.get("data")
    if key_info:
        if isinstance(data, dict) and isinstance(data.get("label"), str):
            return ConnectionStatus.OK, []
        return ConnectionStatus.INVALID_RESPONSE, []
    if not isinstance(data, list) or not all(
        isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"].strip() for item in data
    ):
        return ConnectionStatus.INVALID_RESPONSE, []
    return ConnectionStatus.OK, data


async def request_metadata(
    config: ProviderSettings, api_key: SecretStr | None, *, catalog: bool,
) -> tuple[ProviderCheckResponse, list[dict]]:
    if not config.is_enabled:
        return ProviderCheckResponse(status=ConnectionStatus.DISABLED), []

    router = config.provider_type == ProviderType.OPENROUTER
    key = api_key.get_secret_value().strip() if api_key else ""
    if router and not key:
        return ProviderCheckResponse(status=ConnectionStatus.MISSING_KEY), []
    if router:
        url = "https://openrouter.ai/api/v1/models/user" if catalog else "https://openrouter.ai/api/v1/key"
    else:
        url = f"{config.base_url}/models"
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if key:
        if not key.isascii() or not key.isprintable():
            return ProviderCheckResponse(status=ConnectionStatus.INVALID_KEY), []
        headers["Authorization"] = f"Bearer {key}"

    models = []
    started = monotonic_ns()
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            async with httpx.AsyncClient(
                timeout=TIMEOUT_SECONDS, follow_redirects=False, trust_env=router,
            ) as client:
                async with client.stream("GET", url, headers=headers) as response:
                    status, models = await _read_metadata(
                        response, key_info=router and not catalog,
                        max_bytes=MAX_CATALOG_BYTES if catalog else MAX_RESPONSE_BYTES,
                    )
    except (TimeoutError, httpx.TimeoutException):
        status = ConnectionStatus.TIMEOUT
    except (httpx.RequestError, httpx.InvalidURL, OSError):
        status = ConnectionStatus.UNREACHABLE
    result = ProviderCheckResponse(status=status, latency_ms=(monotonic_ns() - started) // 1_000_000)
    return result, models if status == ConnectionStatus.OK else []


async def check_connection(config: ProviderSettings, api_key: SecretStr | None) -> ProviderCheckResponse:
    result, _ = await request_metadata(config, api_key, catalog=False)
    return result
