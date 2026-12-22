from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Protocol

from pydantic import SecretStr

from logwarden.deployment.docker_install import ConfirmDocker
from logwarden.deployment.schemas import DeploymentPlan, ServerTarget
from logwarden.deployment.state import DeploymentState
from logwarden.users.schemas import UserCreate

ConfirmDeployment = Callable[[DeploymentState], Awaitable[bool]]
RequestAdmin = Callable[[DeploymentState], Awaitable[UserCreate | None]]
ProgressHandler = Callable[[DeploymentState], None]


@dataclass(frozen=True, slots=True)
class CommandResult:
    exit_code: int
    stdout: str = field(repr=False)
    stderr: str = field(repr=False)


class RemoteSession(Protocol):
    def is_closed(self) -> bool: ...

    async def wait_closed(self) -> None: ...

    def forward_api(self, api_port: int) -> AbstractAsyncContextManager[int]: ...

    async def execute(
        self, argv: tuple[str, ...], *, timeout: float, stdin: SecretStr | None = None,
    ) -> CommandResult: ...

    async def upload(self, content: bytes, destination: PurePosixPath, *, mode: int = 0o600) -> None: ...

    async def download(self, source: PurePosixPath, destination: Path, *, size: int, sha256: str) -> None: ...


class RemoteConnector(Protocol):
    def connect(self, server: ServerTarget) -> AbstractAsyncContextManager[RemoteSession]: ...


class DeploymentEngine(Protocol):
    async def deploy(
        self, plan: DeploymentPlan, *, confirm: ConfirmDeployment, on_progress: ProgressHandler,
        confirm_docker: ConfirmDocker | None = None, request_admin: RequestAdmin | None = None,
    ) -> DeploymentState: ...

    async def resume_bootstrap(
        self, state: DeploymentState, *, request_admin: RequestAdmin, on_progress: ProgressHandler,
    ) -> DeploymentState: ...
