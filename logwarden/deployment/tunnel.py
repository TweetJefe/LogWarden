import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx

from logwarden.deployment.contracts import RemoteConnector, RemoteSession
from logwarden.deployment.exceptions import SSHError
from logwarden.deployment.schemas import DeploymentPlan
from logwarden.deployment.state import (
    DeploymentState,
    DeploymentStatus,
    DeploymentStep,
    FailureCode,
    InvalidDeploymentTransition,
)


async def _check_status(client: httpx.AsyncClient, path: str, expected: str) -> None:
    async with client.stream("GET", path, headers={"Accept-Encoding": "identity"}) as response:
        if response.status_code != 200:
            raise SSHError(FailureCode.NOT_READY)
        body = bytearray()
        async for chunk in response.aiter_raw():
            if len(body) + len(chunk) > 4096:
                raise SSHError(FailureCode.NOT_READY)
            body.extend(chunk)
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            raise SSHError(FailureCode.NOT_READY) from None
        if not isinstance(data, dict) or data.get("status") != expected:
            raise SSHError(FailureCode.NOT_READY)


@asynccontextmanager
async def _verified_tunnel(session: RemoteSession, api_port: int) -> AsyncIterator[str]:
    async with session.forward_api(api_port) as port:
        address = f"http://127.0.0.1:{port}"
        try:
            async with asyncio.timeout(10):
                async with httpx.AsyncClient(base_url=address, trust_env=False, follow_redirects=False) as client:
                    await _check_status(client, "/health", "ok")
                    await _check_status(client, "/ready", "ready")
        except (TimeoutError, httpx.TimeoutException):
            raise SSHError(FailureCode.TIMEOUT) from None
        except httpx.RequestError:
            raise SSHError(FailureCode.TUNNEL_FAILED) from None
        yield address


@asynccontextmanager
async def open_api_tunnel(connector: RemoteConnector, plan: DeploymentPlan) -> AsyncIterator[str]:
    async with connector.connect(plan.server) as session:
        async with _verified_tunnel(session, plan.api_port) as address:
            yield address


async def verify_deployment(session: RemoteSession, state: DeploymentState) -> DeploymentState:
    if state.status != DeploymentStatus.RUNNING or state.step != DeploymentStep.VERIFY:
        raise InvalidDeploymentTransition("API verification requires the active verification step")
    async with _verified_tunnel(session, state.plan.api_port):
        return state.complete_step(DeploymentStep.VERIFY)
