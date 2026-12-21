from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Protocol

from logwarden.deployment.docker_install import ConfirmDocker
from logwarden.deployment.schemas import DeploymentPlan, ServerTarget
from logwarden.deployment.state import DeploymentState

ConfirmDeployment = Callable[[DeploymentState], Awaitable[bool]]
ProgressHandler = Callable[[DeploymentState], None]


@dataclass(frozen=True, slots=True)
class CommandResult:
    exit_code: int
    stdout: str = field(repr=False)
    stderr: str = field(repr=False)


class RemoteSession(Protocol):
    async def execute(self, argv: tuple[str, ...], *, timeout: float) -> CommandResult: ...

    async def upload(self, content: bytes, destination: PurePosixPath, *, mode: int = 0o600) -> None: ...


class RemoteConnector(Protocol):
    def connect(self, server: ServerTarget) -> AbstractAsyncContextManager[RemoteSession]: ...


class DeploymentEngine(Protocol):
    async def deploy(
        self, plan: DeploymentPlan, *, confirm: ConfirmDeployment, on_progress: ProgressHandler,
        confirm_docker: ConfirmDocker | None = None,
    ) -> DeploymentState: ...
